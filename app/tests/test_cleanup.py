# -*- coding: utf-8 -*-
"""FRP 遗留清理回归：运行时代码与默认启动脚本不得再引用 frpc/frps/frp。"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

FRP_RE = re.compile(r"\bfrp(?:c|s)?\b", re.IGNORECASE)
RUNTIME_SUFFIXES = {
    ".py", ".js", ".html", ".bat", ".ps1", ".sh",
    ".yaml", ".yml", ".service", ".conf", ".toml",
}


def runtime_files() -> list[Path]:
    files: list[Path] = []
    for name in ("start_demo.py", "启动演示.bat", "停止演示.bat"):
        path = ROOT / name
        if path.is_file():
            files.append(path)
    for directory in ("app", "simulator", "deploy", "scripts", "hardware", ".github"):
        base = ROOT / directory
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT).as_posix()
            if rel.startswith(("app/tests/", "docs/")):
                continue
            if path.suffix.lower() not in RUNTIME_SUFFIXES:
                continue
            # 第三方压缩库不参与扫描，避免误报
            if rel.startswith(("app/static/vendor/", "deploy/edge-kit/server/vendor/")):
                continue
            files.append(path)
    return sorted(set(files))


def test_runtime_and_default_scripts_do_not_reference_frp():
    hits = []
    for path in runtime_files():
        text = path.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), 1):
            if FRP_RE.search(line):
                hits.append(f"{path.relative_to(ROOT)}:{lineno}: {line.strip()[:120]}")
    assert hits == [], "运行时/默认启动脚本仍引用 FRP：\n" + "\n".join(hits)

    # 仅用于 FRP 的模板与启动脚本必须已删除
    for removed in ("simulator/frp", "simulator/2-启动frp隧道.bat", "app/tools/frp"):
        assert not (ROOT / removed).exists(), f"FRP 遗留路径仍存在：{removed}"

    # 文档已明确标注废弃与替代链路
    assert "FRP 已废弃" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert "FRP 已废弃" in (ROOT / "docs" / "ppt-feature-parity.md").read_text(encoding="utf-8")


def test_windows_bat_files_use_crlf_utf8_and_chcp65001():
    """Windows 本地 .bat 启动脚本使用 CRLF、UTF-8（无 BOM）并切换 UTF-8 代码页。"""
    bats = [p for p in ROOT.rglob("*.bat") if ".git" not in p.parts]
    assert bats, "未找到任何 .bat 启动脚本"
    for path in bats:
        raw = path.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"{path.relative_to(ROOT)} 不应带 UTF-8 BOM"
        text = raw.decode("utf-8")
        assert "\r\n" in text and "\n" not in text.replace("\r\n", ""), (
            f"{path.relative_to(ROOT)} 必须使用 CRLF 换行")
        assert "chcp 65001" in text, f"{path.relative_to(ROOT)} 缺少 chcp 65001"
