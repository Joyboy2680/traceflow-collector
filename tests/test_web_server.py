import time
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from web_server import create_app, ensure_self_signed_cert


def _wait_job_done(client: TestClient, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        snap = client.get("/api/search/status").json()
        if not snap["job"]["running"]:
            return snap
        time.sleep(0.05)
    raise AssertionError("Search job did not finish in time")


def test_pwa_shell_and_static_assets(tmp_path: Path):
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as client:
        r = client.get("/")
        assert r.status_code == 200
        assert "TraceFlow Collector" in r.text

        m = client.get("/static/manifest.webmanifest")
        assert m.status_code == 200
        assert "TraceFlow" in m.text

        s = client.get("/static/sw.js")
        assert s.status_code == 200

        v = client.get("/static/vendor/html5-qrcode.min.js")
        assert v.status_code == 200
        assert len(v.content) > 50_000
    app.state.tf.close()


def test_self_signed_https_cert_generation(tmp_path: Path):
    cert, key = ensure_self_signed_cert(tmp_path / "ssl", "192.168.1.50")
    assert cert.exists() and key.exists()
    assert b"BEGIN CERTIFICATE" in cert.read_bytes()
    assert b"BEGIN RSA PRIVATE KEY" in key.read_bytes()
    # เรียกซ้ำด้วย IP เดิมต้องใช้ไฟล์เดิม
    cert2, key2 = ensure_self_signed_cert(tmp_path / "ssl", "192.168.1.50")
    assert cert2 == cert and key2 == key


def test_mobile_scan_undo_search_results_and_exports(tmp_path: Path):
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as client:
        # 1) เปลี่ยนเป็นโหมดทดสอบ (Mock) และตั้ง delay=0
        r = client.post("/api/auth/login", json={"mock_mode": True})
        assert r.status_code == 200
        r = client.put(
            "/api/settings",
            json={"delay_seconds": 0, "tray": "Radome", "tray_sizes": "PCB=24, Radome=18"},
        )
        assert r.status_code == 200
        assert r.json()["settings"]["tray"] == "Radome"

        # 2) สแกนบาร์โค้ด + กันยิงซ้ำ + Undo
        r1 = client.post("/api/batch/scan", json={"value": "1001234567"})
        assert r1.status_code == 200
        assert (r1.json()["tray"], r1.json()["slot"]) == (1, 1)

        r_dup = client.post("/api/batch/scan", json={"value": "1001234567"})
        assert r_dup.status_code == 409

        client.post("/api/batch/scan", json={"value": "WRONG_SCAN"})
        r_undo = client.post("/api/batch/undo")
        assert r_undo.status_code == 200
        assert r_undo.json()["removed"] == "WRONG_SCAN"

        client.post("/api/batch/scan", json={"value": "1001234568"})
        client.post("/api/batch/scan", json={"value": "NOTFOUND_MOBILE"})

        # 3) สั่งค้นหาและรอจนเสร็จ
        r_start = client.post(
            "/api/search/start",
            json={"field": "serial", "research_mode": "new", "headless_search": True},
        )
        assert r_start.status_code == 200
        assert r_start.json()["started"] is True

        snap = _wait_job_done(client)
        assert snap["job"]["ok"] == 2
        assert snap["job"]["not_found"] == 1
        assert snap["job"]["failed"] == 0

        # 4) ตรวจผลลัพธ์บนมือถือ
        res = client.get("/api/results?scope=batch").json()
        assert len(res["serials"]) == 2
        assert len(res["missing"]) == 1
        assert res["missing"][0]["number"] == "NOTFOUND_MOBILE"
        assert res["serials"][0]["processes"]

        # 5) ดาวน์โหลด Excel, CSV และ _Serial.txt
        xlsx_resp = client.get("/api/export/excel?scope=batch")
        assert xlsx_resp.status_code == 200
        wb = load_workbook(BytesIO(xlsx_resp.content))
        assert "สรุป" in wb.sheetnames
        assert "ไม่พบข้อมูล-ผิดพลาด" in wb.sheetnames

        csv_resp = client.get("/api/export/csv?scope=batch")
        assert csv_resp.status_code == 200
        assert "MODEL,TRACKING,SERIAL" in csv_resp.text

        sn_resp = client.get("/api/export/serials?scope=batch")
        assert sn_resp.status_code == 200
        assert "1001234567" in sn_resp.text

        # 6) อัปโหลดไฟล์ .txt และล้างฐานข้อมูลพร้อม Backup
        up = client.post(
            "/api/batch/upload",
            files={"file": ("batch.txt", b"1009999001\n1009999002\n1009999001\n", "text/plain")},
        )
        assert up.status_code == 200
        assert up.json()["count"] == 2
        assert up.json()["duplicates"] == 1

        clr = client.post("/api/db/clear", json={"backup": True})
        assert clr.status_code == 200
        assert clr.json()["backup"] is not None
    app.state.tf.close()
