import csv
import re
from pathlib import Path

from openpyxl import load_workbook

from core import excel_writer, fetcher
from core.db import Database


def _populate_sample_db(tmp_path: Path):
    db = Database(tmp_path)
    cfg, _ = fetcher.load_config(tmp_path)
    cfg["mode"] = "mock"
    cfg["delay_seconds"] = 0

    nums = ["1001234567", "1001234568", "1009999001", "NOTFOUND_001"]
    db.register(nums)
    for n in nums:
        recs, _, hist = fetcher.fetch(n, cfg)
        if recs:
            db.add_results(n, recs)
            db.add_history(n, hist)
            db.mark(n, "done", len(recs))
        else:
            db.mark(n, "not_found", 0, "ไม่พบในระบบ")
    return db, nums


def test_full_workbook_with_missing_sheet_and_hyperlinks(tmp_path: Path):
    db, nums = _populate_sample_db(tmp_path)
    rows = db.results_for(nums)
    hist = db.history_for(nums)
    missing = db.missing_details(nums)
    assert len(missing) == 1 and missing[0]["number"] == "NOTFOUND_001"

    trays = {sn: excel_writer.slot(i, 24) for i, sn in enumerate(nums)}
    out_xlsx = excel_writer.export_path(tmp_path, "Serial")
    excel_writer.write(out_xlsx, rows, hist, title="test", order=nums, trays=trays, missing=missing)

    wb = load_workbook(out_xlsx)
    assert wb.sheetnames[:4] == [
        excel_writer.SUMMARY_SHEET,
        excel_writer.FAIL_SHEET,
        excel_writer.HISTORY_SHEET,
        excel_writer.MISSING_SHEET,
    ]

    # ตรวจชีทไม่พบข้อมูล-ผิดพลาด
    ms = wb[excel_writer.MISSING_SHEET]
    m_rows = list(ms.iter_rows(min_row=3, values_only=True))
    assert len(m_rows) == 1
    assert m_rows[0][1] == "NOTFOUND_001"
    assert (m_rows[0][2], m_rows[0][3]) == (1, 4)

    # ตรวจตาราง PROCESS ในชีทสรุปว่ามี % Pass และ % Fail + กราฟ
    sm = wb[excel_writer.SUMMARY_SHEET]
    assert len(sm._charts) == 1
    head_row = next(r for r in sm.iter_rows(values_only=True) if r and r[0] == "PROCESS" and "% Pass" in r)
    assert "% Fail" in head_row

    # ตรวจลิงก์ SERIAL -> History SN ในทุกชีท MODEL
    hs = wb[excel_writer.HISTORY_SHEET]
    for name in wb.sheetnames[4:]:
        for row in wb[name].iter_rows(min_row=2):
            if str(row[0].value).startswith("TRACKING"):
                continue
            link = row[2].hyperlink
            assert link is not None
            target = int(re.search(r"!A(\d+)$", link.location or link.target).group(1))
            assert hs.cell(row=target, column=1).value.startswith(f"SERIAL  {row[2].value}")

    db.close()


def test_process_drilldown_and_csv_and_tidy(tmp_path: Path):
    db, nums = _populate_sample_db(tmp_path)
    rows = db.results_for(nums)
    hist = db.history_for(nums)
    missing = db.missing_details(nums)
    trays = {sn: excel_writer.slot(i, 18) for i, sn in enumerate(nums)}

    # เจาะดู PROCESS เดียว -> ต้องมีทั้ง serial ปกติและตัวที่ missing
    proc = hist[0]["process"]
    p_xlsx = excel_writer.export_path(tmp_path, "proc")
    excel_writer.write(p_xlsx, rows, hist, order=nums, trays=trays, process=proc, missing=missing)
    wb = load_workbook(p_xlsx)
    assert len(wb.sheetnames) == 1
    ps = wb.worksheets[0]
    exported_sns = [r[1] for r in ps.iter_rows(min_row=3, values_only=True)]
    assert "NOTFOUND_001" in exported_sns

    # ส่งออก CSV
    csv_path = excel_writer.export_path(tmp_path, "Serial", suffix=".csv")
    excel_writer.write_csv(csv_path, rows, trays=trays)
    with csv_path.open("r", encoding="utf-8-sig") as f:
        csv_rows = list(csv.reader(f))
    assert csv_rows[0][0] == "MODEL"
    assert len(csv_rows) == len(rows) + 1

    # ย้ายไฟล์เก่าใน Excel/ เข้าโฟลเดอร์วันที่
    stray = tmp_path / excel_writer.EXPORT_DIR / "legacy.xlsx"
    stray.write_bytes(b"demo")
    assert excel_writer.tidy(tmp_path) == 1
    assert not stray.exists()
    db.close()
