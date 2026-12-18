# -*- coding: utf-8 -*-
"""大屏 HLS 配置接口、静态资源与前端接入测试。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[2]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import app as app_mod  # noqa: E402


def make_config(tmp_path):
    return {
        "TESTING": True,
        "SECRET_KEY": "hls-test-key",
        "DB_BACKEND": "sqlite",
        "DB_PATH": str(tmp_path / "hls.db"),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
    }


@pytest.fixture()
def client(tmp_path):
    app = app_mod.create_app(make_config(tmp_path))
    return app.test_client()


def test_screen_dashboard_returns_default_hls_config(client):
    res = client.get("/api/screen/dashboard")
    assert res.status_code == 200
    body = res.get_json()
    assert body["code"] == 0
    hls = body["hls"]
    assert hls == {
        "enabled": True,
        "path": "cam/cam1",
        "url": "/hls/cam/cam1/index.m3u8",
        "type": "application/vnd.apple.mpegurl",
    }
    # 指定 farm_id 时也返回同一套大屏 HLS 配置
    farm_body = client.get("/api/screen/dashboard?farm_id=1").get_json()
    assert farm_body["hls"] == hls


def test_screen_hls_path_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("SCREEN_HLS_PATH", "/cam/cam2/")
    app = app_mod.create_app(make_config(tmp_path))
    res = app.test_client().get("/api/screen/dashboard")
    hls = res.get_json()["hls"]
    assert hls["enabled"] is True
    assert hls["path"] == "cam/cam2"
    assert hls["url"] == "/hls/cam/cam2/index.m3u8"


@pytest.mark.parametrize("bad_path", ["", "/", "../secret", "cam/../cam1", "cam/cam 1"])
def test_screen_hls_invalid_path_disables_card(tmp_path, monkeypatch, bad_path):
    monkeypatch.setenv("SCREEN_HLS_PATH", bad_path)
    app = app_mod.create_app(make_config(tmp_path))
    hls = app.test_client().get("/api/screen/dashboard").get_json()["hls"]
    assert hls["enabled"] is False
    assert hls["path"] is None
    assert hls["url"] is None


def test_screen_html_includes_local_hls_assets_and_card(client):
    html = client.get("/").get_data(as_text=True)
    assert "hls.min.js" in html
    assert "hls-cam.js" in html
    assert "cdn.jsdelivr.net" not in html and "unpkg.com" not in html
    assert 'id="hlsCard"' in html
    assert 'data-hls="1"' in html
    assert 'id="hlsVideo"' in html
    assert 'id="hlsOfflineTitle"' in html
    assert 'id="hlsTag"' in html
    # 第二张卡片：指派画面（cam/cam2）
    assert 'id="hlsCard2"' in html
    assert html.count('data-hls="1"') == 2
    assert "USB · cam/cam1" in html and "指派 · cam/cam2" in html
    assert client.get("/static/hls.min.js").status_code == 200
    hls_js = client.get("/static/hls-cam.js")
    assert hls_js.status_code == 200
    js = hls_js.get_data(as_text=True)
    for token in ("nativeSupported", "scheduleReconnect", "showLoading", "showOffline",
                  "ScreenHls", "application/vnd.apple.mpegurl"):
        assert token in js
    # LL-HLS 默认开启 + 配置开关回退普通 HLS
    assert "lowLatencyMode: true" in js
    assert "liveSyncDurationCount: 1" in js
    assert "lowLatencyMode = false" in js
    assert "liveSyncDurationCount = 2" in js
    # 每张卡片独立 controller（独立定时器/Hls 实例），支持销毁清理
    assert "createController" in js
    assert "controllers = new Map()" in js
    assert "function destroy()" in js
    assert "clearInterval" in js and "clearTimeout" in js
    assert "ScreenHls.destroy" in (ROOT / "app" / "static" / "screen.js").read_text(encoding="utf-8")

    screen_js = (ROOT / "app" / "static" / "screen.js").read_text(encoding="utf-8")
    assert "ScreenHls" in screen_js and "body.hls" in screen_js
    assert "body.hls_streams" in screen_js and "hls_llhls" in screen_js
    assert 'tile.dataset.hls === "1"' in screen_js
    hls_min = ROOT / "app" / "static" / "hls.min.js"
    assert hls_min.is_file() and hls_min.stat().st_size > 100_000


def test_screen_dashboard_returns_two_hls_streams_by_default(client):
    body = client.get("/api/screen/dashboard").get_json()
    streams = body["hls_streams"]
    assert len(streams) == 2
    assert [s["label"] for s in streams] == ["USB", "指派"]
    assert [s["path"] for s in streams] == ["cam/cam1", "cam/cam2"]
    assert [s["url"] for s in streams] == [
        "/hls/cam/cam1/index.m3u8", "/hls/cam/cam2/index.m3u8"]
    assert all(s["type"] == "application/vnd.apple.mpegurl" for s in streams)
    assert body["hls_llhls"] is True
    # 兼容旧前端的单路字段仍指向第一路（USB）
    assert body["hls"]["path"] == "cam/cam1"
    assert body["hls"]["url"] == "/hls/cam/cam1/index.m3u8"


def test_screen_hls_streams_env_multiple_and_single(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    monkeypatch.setenv("SCREEN_HLS_STREAMS", "主画面=cam/cam1, 备用=cam/cam2")
    app = app_mod.create_app(cfg)
    body = app.test_client().get("/api/screen/dashboard").get_json()
    assert [(s["label"], s["path"]) for s in body["hls_streams"]] == [
        ("主画面", "cam/cam1"), ("备用", "cam/cam2")]

    # 只配一路：单卡片兼容，仍返回可用的一路
    monkeypatch.setenv("SCREEN_HLS_STREAMS", "cam/cam9")
    app2 = app_mod.create_app(cfg)
    body2 = app2.test_client().get("/api/screen/dashboard").get_json()
    assert len(body2["hls_streams"]) == 1
    assert body2["hls_streams"][0]["path"] == "cam/cam9"
    assert body2["hls"]["enabled"] is True and body2["hls"]["path"] == "cam/cam9"


def test_screen_hls_hub_path_can_be_disabled_and_llhls_toggle(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    monkeypatch.delenv("SCREEN_HLS_STREAMS", raising=False)
    monkeypatch.delenv("SCREEN_HLS_PATH", raising=False)
    monkeypatch.setenv("SCREEN_HLS_HUB_PATH", "")
    monkeypatch.setenv("SCREEN_HLS_LLHLS", "0")
    app = app_mod.create_app(cfg)
    body = app.test_client().get("/api/screen/dashboard").get_json()
    assert len(body["hls_streams"]) == 1
    assert body["hls_streams"][0]["path"] == "cam/cam1"
    assert body["hls_llhls"] is False
    assert body["hls"]["path"] == "cam/cam1"


def test_screen_hls_invalid_streams_are_ignored(tmp_path, monkeypatch):
    cfg = make_config(tmp_path)
    monkeypatch.delenv("SCREEN_HLS_PATH", raising=False)
    monkeypatch.delenv("SCREEN_HLS_HUB_PATH", raising=False)
    monkeypatch.setenv("SCREEN_HLS_STREAMS", "bad=../secret, ok=cam/cam2")
    app = app_mod.create_app(cfg)
    body = app.test_client().get("/api/screen/dashboard").get_json()
    assert [(s["label"], s["path"]) for s in body["hls_streams"]] == [("ok", "cam/cam2")]

    # 显式空字符串：关闭全部 HLS 卡片（旧前端 hls.enabled=false）
    monkeypatch.setenv("SCREEN_HLS_STREAMS", "")
    app2 = app_mod.create_app(cfg)
    body2 = app2.test_client().get("/api/screen/dashboard").get_json()
    assert body2["hls_streams"] == []
    assert body2["hls"]["enabled"] is False
