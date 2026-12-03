"""ชุดทดสอบอัตโนมัติสำหรับ Auto SIIX Engine และ Mobile Server API (/api/auto/*)"""

from __future__ import annotations

import csv
import time
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from core import auto_siix
from web_server import create_app

SN1 = "110700000000000001"
SN2 = "110700000000000002"
SN3 = "110700000000000003"


def _read_csv_rows(path: str | Path) -> list[list[str]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f))


def test_defect_symptoms_count_and_constants():
    assert len(auto_siix.RW_DEFECT_OPTIONS) == 36
    assert auto_siix.RW_DEFECT in auto_siix.RW_DEFECT_OPTIONS
    assert auto_siix.RW_ACTION in auto_siix.RW_ACTION_OPTIONS
    assert len(auto_siix.DEFAULT_PROCESSES) == 5


def test_split_tracking_and_parse_prod_lines():
    assert auto_siix.split_tracking("9999000001-1") == ("9999000001", "1")
    try:
        auto_siix.split_tracking("9999000001")
    except RuntimeError:
        pass
    else:
        raise AssertionError("split_tracking must reject code without '-'")

    lines = [
        "9999000001-1",
        SN1,
        SN2,
        "9999000002-3",
        SN3,
    ]
    parsed = auto_siix.parse_prod_lines(lines)
    assert len(parsed) == 2
    assert parsed[0]["tracking"] == "9999000001-1"
    assert parsed[0]["serials"] == [SN1, SN2]
    assert parsed[1]["tracking"] == "9999000002-3"
    assert parsed[1]["serials"] == [SN3]


def test_read_serial_files_and_classify_and_group(tmp_path: Path):
    f1 = tmp_path / "batch1.txt"
    f1.write_text(f"{SN1}\n{SN2}\nSHORT123\n{SN1}\n", encoding="utf-8")
    valid, warnings = auto_siix.read_serial_files([f1])
    assert valid == [SN1, SN2]
    assert len(warnings) == 2
    assert any("SHORT123" in w for w in warnings)
    assert any("ซ้ำ" in w for w in warnings)

    assert auto_siix.classify_result("OK", "Saved")[0] == "OK"
    assert auto_siix.classify_result("TIMEOUT", "")[0] == "TIMEOUT"
    assert auto_siix.classify_result("NG", "Transition not allowed tracking 111 -> 222")[0] == "OTHER"
    assert auto_siix.classify_result("NG", "Already passed limit for process UV CURING OK")[0] == "LIMIT"
    assert auto_siix.classify_result("NG", "No SN specification")[0] == "WARN"

    grouped = auto_siix.group_jobs(
        [
            {"id": "1", "tracking": "9999000001-1", "serials": [SN1]},
            {"id": "2", "tracking": "9999000002-1", "serials": [SN2]},
            {"id": "3", "tracking": "9999000001-1", "serials": [SN3]},
        ]
    )
    assert len(grouped) == 2
    assert grouped[0]["tracking"] == "9999000001-1"
    assert len(grouped[0]["sets"]) == 2


def test_check_one_verdicts():
    verdict, _detail, _rows = auto_siix.check_one([], "9999000001-1", "UV CURING")
    assert verdict == "ไม่เจอในระบบ"

    # API จริงของ MES ส่ง tracking เป็นเลขหน้าขีดและ lot แยกคอลัมน์
    rows_ok = [{"tracking": "9999000001", "lot": "1", "process": "UV CURING", "resultDesc": "Pass", "model": "DEMO-A"}]
    verdict, _detail, _rows = auto_siix.check_one(rows_ok, "9999000001-1", "UV CURING")
    assert verdict == "ถูกต้อง"

    rows_wrong_trk = [{"tracking": "8888000001", "lot": "1", "process": "UV CURING", "resultDesc": "Pass", "model": "DEMO-A"}]
    verdict, _detail, _rows = auto_siix.check_one(rows_wrong_trk, "9999000001-1", "UV CURING")
    assert verdict == "Tracking ไม่ตรง"


def test_run_trace_record_job_mock_with_verify_excel(tmp_path: Path):
    web = auto_siix.MockAutoSiixWeb(log=lambda _m: None)
    jobs = [{"id": "j1", "file": "demo.txt", "tracking": "9999000001-1", "serials": [SN1, SN2]}]
    res = auto_siix.run_trace_record_job(
        web,
        jobs,
        {"judge": auto_siix.PROC_FROM_WEB, "verify": True},
        tmp_path,
        log=lambda _m: None,
    )
    assert res["ok"] == 2
    assert res["total"] == 2

    trace_csv = _read_csv_rows(res["files"]["csv"])
    assert trace_csv[0] == ["time", "tracking", "serial", "รอบ", "ผล", "อาการ", "ข้อความจากเว็บ"]
    assert len(trace_csv) == 3

    verify_csv = _read_csv_rows(res["verify_files"]["csv"])
    assert verify_csv[0] == [
        "serial",
        "tracking ที่ใส่",
        "ผลตรวจ",
        "รายละเอียด",
        "model",
        "tracking จริง",
        "process",
        "result",
        "station",
        "lot",
    ]
    assert len(verify_csv) == 3

    wb = load_workbook(res["verify_files"]["xlsx"])
    assert "สรุป" in wb.sheetnames
    assert len(wb.sheetnames) >= 2


def test_run_cancel_sn_job_mock(tmp_path: Path):
    web = auto_siix.MockAutoSiixWeb(log=lambda _m: None)
    res = auto_siix.run_cancel_sn_job(
        web,
        [SN1, SN2],
        {"start_process": auto_siix.PROC_FROM_WEB, "cancel_mode": "single", "try_next": True, "stop_after_one": False},
        tmp_path,
        log=lambda _m: None,
    )
    assert res["ok"] == 2
    rows = _read_csv_rows(res["files"]["csv"])
    assert rows[0] == ["time", "serial", "process", "status", "message"]
    assert len(rows) == 3


def test_run_engineer_analysis_job_mock(tmp_path: Path):
    web = auto_siix.MockAutoSiixWeb(log=lambda _m: None)
    res = auto_siix.run_engineer_analysis_job(web, [SN1, SN2], tmp_path, log=lambda _m: None)
    assert res["ok"] == 2
    rows = _read_csv_rows(res["csv"])
    assert rows[0] == ["ลำดับ", "Serial", "ผล", "รายละเอียด", "Model", "Tracking", "Process", "Result เดิม"]
    assert len(rows) == 3


def test_run_production_rework_job_mock(tmp_path: Path):
    web = auto_siix.MockAutoSiixWeb(log=lambda _m: None)
    res = auto_siix.run_production_rework_job(
        web,
        [SN1, SN2],
        {
            "error_msg": auto_siix.RW_ERROR_MSG,
            "position": "C101",
            "defect": auto_siix.RW_DEFECT,
            "action": auto_siix.RW_ACTION,
        },
        tmp_path,
        log=lambda _m: None,
    )
    assert res["ok"] == 2
    rows = _read_csv_rows(res["csv"])
    assert rows[0] == ["ลำดับ", "Serial", "ผล", "รายละเอียด", "Model", "Tracking", "ค่าที่เลือก", "แถว Rework", "กด Pass ได้"]
    assert len(rows) == 3


def _wait_auto_idle(client: TestClient, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        r = client.get("/api/auto/state")
        assert r.status_code == 200
        last = r.json()
        if not last["job"]["running"]:
            return last
        time.sleep(0.05)
    return last


def test_mobile_api_auto_siix_endpoints(tmp_path: Path):
    app = create_app(data_dir=tmp_path / "data", settings_path=tmp_path / "settings.json")
    client = TestClient(app)

    # เปิดโหมด mock และเพิ่ม Serial เข้า batch
    assert client.post("/api/auth/login", json={"mock_mode": True}).status_code == 200
    assert client.post("/api/batch/paste", json={"text": f"{SN1}\n{SN2}\n"}).status_code == 200

    st = client.get("/api/auto/state").json()
    assert len(st["defect_options"]) == 36
    assert st["batch_count"] == 2

    # 1) Trace Record — เช็ค validation tracking
    bad_trk = client.post("/api/auto/trace-record", json={"tracking": "BAD"})
    assert bad_trk.status_code == 400

    r = client.post("/api/auto/trace-record", json={"tracking": "9999000001-1", "verify": True})
    assert r.status_code == 200
    done = _wait_auto_idle(client)
    assert any(f["name"].startswith("verify_") and f["name"].endswith(".xlsx") for f in done["files"])

    # 2) Rework 13 ขั้น
    r = client.post(
        "/api/auto/rework",
        json={
            "error_msg": "REWORK",
            "position": "U1",
            "defect": auto_siix.RW_DEFECT,
            "action": auto_siix.RW_ACTION,
        },
    )
    assert r.status_code == 200
    done = _wait_auto_idle(client)
    rw_file = next(f["name"] for f in done["files"] if f["name"].startswith("rework_result_"))
    dl = client.get(f"/api/auto/file/{rw_file}")
    assert dl.status_code == 200
    assert "กด Pass ได้" in dl.text

    # 3) Cancel SN
    r = client.post("/api/auto/cancel-sn", json={"cancel_mode": "single", "try_next": True})
    assert r.status_code == 200
    done = _wait_auto_idle(client)
    assert any(f["name"].startswith("cancel_result_") for f in done["files"])

    # 4) Engineer Trace Analysis
    r = client.post("/api/auto/analysis", json={})
    assert r.status_code == 200
    done = _wait_auto_idle(client)
    assert any(f["name"].startswith("analysis_result_") for f in done["files"])

    # 5) Stop endpoints & path traversal protection
    assert client.post("/api/auto/stop").status_code == 200
    assert client.post("/api/auto/emergency-stop").status_code == 200
    assert client.get("/api/auto/file/..%2Fsettings.json").status_code in (400, 404)
    app.state.tf.close()
