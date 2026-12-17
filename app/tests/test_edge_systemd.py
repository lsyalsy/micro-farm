# -*- coding: utf-8 -*-
"""VM 边缘网关 systemd 单元、安装脚本与 README 的静态/沙箱校验测试。"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_edge_kit_systemd_units_and_scripts(tmp_path):
    systemd_dir = ROOT / "deploy" / "edge-kit" / "systemd"
    gateway_unit = (systemd_dir / "microfarm-gateway.service").read_text(encoding="utf-8")
    video_unit = (systemd_dir / "microfarm-pushcamera.service").read_text(encoding="utf-8")
    install_sh = (systemd_dir / "install_services.sh").read_text(encoding="utf-8")
    uninstall_sh = (systemd_dir / "uninstall_services.sh").read_text(encoding="utf-8")

    for unit in (gateway_unit, video_unit):
        assert "After=network-online.target" in unit
        assert "Wants=network-online.target" in unit
        assert "User=@RUN_USER@" in unit and "User=root" not in unit
        assert "Restart=on-failure" in unit and "RestartSec=3" in unit
        assert "ExecStart=@KIT_DIR@/" in unit
        assert "StartLimitIntervalSec=0" in unit
    assert "WorkingDirectory=@KIT_DIR@/gateway" in gateway_unit
    assert "WorkingDirectory=@KIT_DIR@/video" in video_unit
    assert "EnvironmentFile=@KIT_DIR@/video/video.env" in video_unit

    for script in (install_sh, uninstall_sh):
        assert script.startswith("#!/usr/bin/env bash")
        assert "set -euo pipefail" in script
    assert "KIT_DIR_ARG=\"${1:-" in install_sh and "RUN_USER_ARG" in install_sh
    assert "chmod 600 \"$VIDEO_ENV\"" in install_sh
    assert "systemctl daemon-reload" in install_sh
    assert "systemctl enable --now microfarm-gateway.service microfarm-pushcamera.service" in install_sh
    assert "systemctl disable --now" in uninstall_sh
    assert "rm -f \"/etc/systemd/system/$unit\"" in uninstall_sh
    assert "--purge" in uninstall_sh

    for script in (systemd_dir / "install_services.sh", systemd_dir / "uninstall_services.sh"):
        res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr

    # 渲染占位符后用 systemd-analyze verify 校验（无 systemd 时跳过并保留静态断言）
    analyze = shutil.which("systemd-analyze")
    if not analyze:
        pytest.skip("沙箱未安装 systemd-analyze，已完成静态校验")
    kit_dir = (ROOT / "deploy" / "edge-kit").resolve()
    run_user = subprocess.run(["id", "-un"], capture_output=True, text=True, check=True).stdout.strip()
    run_group = subprocess.run(["id", "-gn"], capture_output=True, text=True, check=True).stdout.strip()
    python_bin = shutil.which("python3") or "/usr/bin/python3"
    env_file = tmp_path / "video.env"
    env_file.write_text("WIN_HOST=192.0.2.10\nSTREAM_PATH=cam/cam1\n", encoding="utf-8")
    rendered = []
    for name, content in (("microfarm-gateway.service", gateway_unit),
                          ("microfarm-pushcamera.service", video_unit)):
        text = (content.replace("@KIT_DIR@", str(kit_dir))
                .replace("@RUN_USER@", run_user)
                .replace("@RUN_GROUP@", run_group)
                .replace("@PYTHON_BIN@", python_bin))
        if name == "microfarm-pushcamera.service":
            text = text.replace(f"EnvironmentFile={kit_dir}/video/video.env",
                                f"EnvironmentFile={env_file}")
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        assert "@" not in path.read_text(encoding="utf-8").replace("Documentation=", "")
        rendered.append(str(path))
    verify = subprocess.run([analyze, "verify", *rendered], capture_output=True, text=True)
    assert verify.returncode == 0, verify.stderr + verify.stdout


def test_edge_kit_readme_systemd_sections():
    readme = (ROOT / "deploy" / "edge-kit" / "README.md").read_text(encoding="utf-8")
    assert "systemd 托管" in readme
    assert "install_services.sh" in readme and "uninstall_services.sh" in readme
    assert "journalctl -u microfarm-gateway" in readme
    assert "网络" in readme and "晚就绪" in readme
    assert "调试时可继续前台手动跑" in readme and "run_gateway.sh" in readme
