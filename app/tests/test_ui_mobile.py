# -*- coding: utf-8 -*-
"""前端本地 Bootstrap/移动端适配与 VM systemd 单元静态测试。"""
from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
import sys  # noqa: E402

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
import app as app_mod  # noqa: E402


@pytest.fixture
def app(tmp_path):
    return app_mod.create_app({
        "TESTING": True,
        "SECRET_KEY": "ui-test",
        "DB_BACKEND": "sqlite",
        "DB_PATH": str(tmp_path / "ui.db"),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
    })


@pytest.fixture
def client(app):
    return app.test_client()


def test_bootstrap_local_assets_and_no_cdn(client, app):
    vendor = ROOT / "app" / "static" / "vendor" / "bootstrap"
    css = vendor / "bootstrap.min.css"
    js = vendor / "bootstrap.bundle.min.js"
    assert css.is_file() and css.stat().st_size > 100_000
    assert js.is_file() and js.stat().st_size > 50_000
    assert "Bootstrap  v5." in css.read_text(encoding="utf-8", errors="ignore")

    login = client.get("/login").get_data(as_text=True)
    screen = client.get("/").get_data(as_text=True)
    assert client.post("/api/auth/login", json={
        "username": "admin", "password": "admin123"}).status_code == 200
    dashboard = client.get("/dashboard").get_data(as_text=True)
    for name, html in (("login", login), ("dashboard", dashboard), ("screen", screen)):
        assert "vendor/bootstrap/bootstrap.min.css" in html, name
        assert "vendor/bootstrap/bootstrap.bundle.min.js" in html, name
        assert "cdn.jsdelivr.net" not in html and "unpkg.com" not in html, name
        assert "viewport" in html and "width=device-width" in html, name
    # 三页均使用 Bootstrap grid/utilities/components
    assert "row" in login and "col-" in login and "form-control" in login and "btn" in login
    assert "row-cols-" in dashboard and "table-responsive" in dashboard and "btn" in dashboard
    assert "row-cols-" in screen and "btn" in screen
    assert client.get("/static/vendor/bootstrap/bootstrap.min.css").status_code == 200
    assert client.get("/static/vendor/bootstrap/bootstrap.bundle.min.js").status_code == 200
    # 大屏深色主题保留，不能被 Bootstrap 默认白底覆盖
    screen_css = (ROOT / "app" / "static" / "screen.css").read_text(encoding="utf-8")
    assert "--bg:#051311" in screen_css and "body{" in screen_css
    assert "@media (max-width:600px)" in screen_css
    assert "grid-template-columns:1fr" in screen_css
    # Dashboard 移动端适配
    style_css = (ROOT / "app" / "static" / "style.css").read_text(encoding="utf-8")
    assert "@media (max-width:575.98px)" in style_css
    assert "min-height:44px" in style_css
    assert ".form-control" in style_css


def test_canvas_resize_hooks_present():
    screen_js = (ROOT / "app" / "static" / "screen.js").read_text(encoding="utf-8")
    app_js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    for js in (screen_js, app_js):
        assert "getBoundingClientRect" in js
        assert "canvas.width" in js and "canvas.height" in js
        assert "addEventListener(\"resize\"" in js
    assert "drawAll(state.data)" in screen_js
    assert "redrawHistoryCharts" in app_js and "ResizeObserver" in app_js
    assert "state.historyData" in app_js and "state.allHistoryData" in app_js
