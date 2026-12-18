# -*- coding: utf-8 -*-
"""VM 边缘网关 systemd 单元、安装脚本与 README 的静态/沙箱校验测试。"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_edge_kit_systemd_units_and_scripts(tmp_path):
    systemd_dir = ROOT / "deploy" / "edge-kit" / "systemd"
    gateway_unit = (systemd_dir / "microfarm-gateway.service").read_text(encoding="utf-8")
    video_unit = (systemd_dir / "microfarm-pushcamera.service").read_text(encoding="utf-8")
    hub_unit = (systemd_dir / "microfarm-pushcamera-hub.service").read_text(encoding="utf-8")
    install_sh = (systemd_dir / "install_services.sh").read_text(encoding="utf-8")
    uninstall_sh = (systemd_dir / "uninstall_services.sh").read_text(encoding="utf-8")

    for unit in (gateway_unit, video_unit, hub_unit):
        assert "After=network-online.target" in unit
        assert "Wants=network-online.target" in unit
        assert "User=@RUN_USER@" in unit and "User=root" not in unit
        assert "Restart=on-failure" in unit and "RestartSec=3" in unit
        assert "ExecStart=@KIT_DIR@/" in unit
        assert "StartLimitIntervalSec=0" in unit
    assert "WorkingDirectory=@KIT_DIR@/gateway" in gateway_unit
    assert "WorkingDirectory=@KIT_DIR@/video" in video_unit
    assert "EnvironmentFile=@KIT_DIR@/video/video.env" in video_unit
    assert "WorkingDirectory=@KIT_DIR@/video" in hub_unit
    assert "EnvironmentFile=@KIT_DIR@/video/video.env" in hub_unit
    assert "Environment=PUSH_ROLE=hub" in hub_unit
    assert "8210" in hub_unit and "cam/cam2" in hub_unit

    for script in (install_sh, uninstall_sh):
        assert script.startswith("#!/usr/bin/env bash")
        assert "set -euo pipefail" in script
    assert "KIT_DIR_ARG=\"${1:-" in install_sh and "RUN_USER_ARG" in install_sh
    assert "chmod 600 \"$VIDEO_ENV\"" in install_sh
    assert "systemctl daemon-reload" in install_sh
    assert "systemctl enable --now microfarm-gateway.service microfarm-pushcamera.service" in install_sh
    assert "microfarm-pushcamera-hub.service" in install_sh
    assert "render_unit microfarm-pushcamera-hub.service" in install_sh
    assert "systemctl disable --now" in uninstall_sh
    assert "microfarm-pushcamera-hub.service" in uninstall_sh
    assert "rm -f \"/etc/systemd/system/$unit\"" in uninstall_sh
    assert "--purge" in uninstall_sh

    # systemd 脚本面向 Linux：Windows 的 bash 通常是 WSL 占位程序，无法校验 Windows 路径脚本
    bash = shutil.which("bash") if os.name != "nt" else None
    if bash:
        for script in (systemd_dir / "install_services.sh", systemd_dir / "uninstall_services.sh"):
            res = subprocess.run([bash, "-n", str(script)], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace")
            assert res.returncode == 0, res.stderr
    elif os.name != "nt":
        pytest.fail("未找到可用的 bash，无法校验 systemd 脚本语法")

    # 渲染占位符后用 systemd-analyze verify 校验（无 systemd 时跳过并保留静态断言）
    analyze = shutil.which("systemd-analyze")
    if not analyze:
        pytest.skip("当前环境未安装 systemd-analyze，已完成静态断言校验")
    kit_dir = (ROOT / "deploy" / "edge-kit").resolve()
    run_user = subprocess.run(["id", "-un"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", check=True).stdout.strip()
    run_group = subprocess.run(["id", "-gn"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", check=True).stdout.strip()
    python_bin = shutil.which("python3") or "/usr/bin/python3"
    env_file = tmp_path / "video.env"
    env_file.write_text("WIN_HOST=192.0.2.10\nSTREAM_PATH=cam/cam1\n", encoding="utf-8")
    rendered = []
    for name, content in (("microfarm-gateway.service", gateway_unit),
                          ("microfarm-pushcamera.service", video_unit),
                          ("microfarm-pushcamera-hub.service", hub_unit)):
        text = (content.replace("@KIT_DIR@", str(kit_dir))
                .replace("@RUN_USER@", run_user)
                .replace("@RUN_GROUP@", run_group)
                .replace("@PYTHON_BIN@", python_bin))
        if "pushcamera" in name:
            text = text.replace(f"EnvironmentFile={kit_dir}/video/video.env",
                                f"EnvironmentFile={env_file}")
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        assert "@" not in path.read_text(encoding="utf-8").replace("Documentation=", "")
        rendered.append(str(path))
    verify = subprocess.run([analyze, "verify", *rendered], capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    assert verify.returncode == 0, verify.stderr + verify.stdout


def test_edge_kit_readme_systemd_sections():
    readme = (ROOT / "deploy" / "edge-kit" / "README.md").read_text(encoding="utf-8")
    assert "systemd 托管" in readme
    assert "install_services.sh" in readme and "uninstall_services.sh" in readme
    assert "journalctl -u microfarm-gateway" in readme
    assert "网络" in readme and "晚就绪" in readme
    assert "调试时可继续前台手动跑" in readme and "run_gateway.sh" in readme


def _parse_unit_env(unit_text: str) -> dict:
    env = {}
    for line in unit_text.splitlines():
        line = line.strip()
        if line.startswith("Environment="):
            key, _, value = line[len("Environment="):].partition("=")
            env[key] = value
    return env


def test_rendered_gateway_unit_env_is_read_by_gateway(tmp_path, monkeypatch):
    """渲染后的 systemd 环境变量名必须与 gateway.py ENV_MAP 一致，并高于 config.yaml。"""
    import importlib.util
    import re

    systemd_dir = ROOT / "deploy" / "edge-kit" / "systemd"
    unit_template = (systemd_dir / "microfarm-gateway.service").read_text(encoding="utf-8")
    install_sh = (systemd_dir / "install_services.sh").read_text(encoding="utf-8")
    # 模板中的每个占位符都必须由 install_services.sh 替换
    placeholders = set(re.findall(r"@[A-Z_]+@", unit_template))
    assert placeholders
    for placeholder in placeholders:
        assert placeholder in install_sh, f"install_services.sh 未处理占位符 {placeholder}"

    rendered = (unit_template
                .replace("@KIT_DIR@", str((ROOT / "deploy" / "edge-kit").resolve()))
                .replace("@RUN_USER@", "edge")
                .replace("@RUN_GROUP@", "edge")
                .replace("@PYTHON_BIN@", "/usr/bin/python3"))
    assert not re.findall(r"@[A-Z_]+@", rendered)
    unit_env = _parse_unit_env(rendered)
    assert unit_env["GATEWAY_LISTEN_HOST"] == "0.0.0.0"
    assert unit_env["GATEWAY_LISTEN_PORT"] == "8080"
    assert "GATEWAY_HOST" not in unit_env and "GATEWAY_PORT" not in unit_env

    gateway_path = ROOT / "deploy" / "edge-kit" / "gateway" / "gateway.py"
    spec = importlib.util.spec_from_file_location("edge_kit_gateway_under_test", gateway_path)
    gateway = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gateway)
    # unit 注入的网关环境变量必须都能被程序识别（PY 仅由 run_gateway.sh 读取）
    for key in unit_env:
        if key == "PY":
            continue
        assert key in gateway.ENV_MAP, f"gateway.py 未读取 unit 环境变量 {key}"
    assert {"GATEWAY_LISTEN_HOST", "GATEWAY_LISTEN_PORT"} <= set(gateway.ENV_MAP)

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "listen:\n"
        "  host: 127.0.0.9\n"
        "  port: 9999\n"
        "cloud:\n"
        "  base_url: http://127.0.0.1:9\n"
        "storage:\n"
        "  db_path: data/test-queue.db\n",
        encoding="utf-8")
    # 清理其他环境变量，确保只观察 unit 渲染出的环境变量效果
    for key in gateway.ENV_MAP:
        monkeypatch.delenv(key, raising=False)
    # config.yaml 生效（优先级：默认值 < config.yaml）
    file_cfg = gateway.merge_config(gateway.load_config_file(config_path))
    assert file_cfg["listen"]["host"] == "127.0.0.9"
    assert file_cfg["listen"]["port"] == 9999
    # 注入 unit 渲染后的 Environment 行：环境变量覆盖 config.yaml
    for key, value in unit_env.items():
        monkeypatch.setenv(key, value)
    merged = gateway.merge_config(gateway.load_config_file(config_path))
    assert merged["listen"]["host"] == "0.0.0.0"
    assert merged["listen"]["port"] == 8080
    assert merged["cloud"]["base_url"] == "http://127.0.0.1:9"
