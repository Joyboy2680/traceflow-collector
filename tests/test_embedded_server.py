"""ทดสอบ EmbeddedMobileServer (เปิดเซิร์ฟเวอร์จริงทั้ง HTTP และ HTTPS บน background thread)"""

import socket
import ssl
import urllib.request
import json

from core.embedded_server import EmbeddedMobileServer


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_embedded_server_https_and_sync_creds(tmp_path):
    port = _free_port()
    srv = EmbeddedMobileServer()
    try:
        ok = srv.start(
            host="127.0.0.1",
            port=port,
            use_https=True,
            data_dir=tmp_path / "mobile_data",
            creds=("emp_001", "secret_pw"),
            wait=True,
            wait_timeout=6.0,
        )
        assert ok is True
        st = srv.status()
        assert st["running"] is True
        assert st["scheme"] == "https"
        assert st["port"] == port
        assert st["logged_in_user"] == "emp_001"

        ctx = ssl._create_unverified_context()
        with urllib.request.urlopen(f"https://127.0.0.1:{port}/api/state", context=ctx, timeout=4) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["auth"]["logged_in"] is True
            assert data["auth"]["username"] == "emp_001"

        with urllib.request.urlopen(f"https://127.0.0.1:{port}/", context=ctx, timeout=4) as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert "TraceFlow" in html

        # ทดสอบซิงก์บัญชีใหม่แบบสดๆ
        srv.sync_creds("emp_002", "new_pw")
        with urllib.request.urlopen(f"https://127.0.0.1:{port}/api/state", context=ctx, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            assert data["auth"]["logged_in"] is True
            assert data["auth"]["username"] == "emp_002"
    finally:
        srv.stop()
    assert srv.is_running is False


def test_embedded_server_detects_port_conflict(tmp_path):
    port = _free_port()
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", port))
    blocker.listen(1)
    srv = EmbeddedMobileServer()
    try:
        ok = srv.start(
            host="127.0.0.1",
            port=port,
            use_https=False,
            data_dir=tmp_path / "conflict_data",
            wait=True,
        )
        assert ok is False
        st = srv.status()
        assert st["running"] is False
        assert str(port) in st["error"]
    finally:
        srv.stop()
        blocker.close()
