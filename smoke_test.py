"""ทดสอบทั้งสายงาน (End-to-End Smoke Test) โดยไม่เปิด GUI

รัน: python smoke_test.py
"""

import shutil
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

from core import excel_writer, fetcher, txt_reader
from core.db import Database

# กันภาษาไทยพังบน Windows console (cp1252/cp874)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TXT = Path("sample/numbers.txt")
OUT = Path("out_test")
shutil.rmtree(OUT, ignore_errors=True)

numbers, dupes = txt_reader.parse_lines_with_stats(TXT)
print(f"1) อ่านเลขได้ {len(numbers)} ตัว (ตัดซ้ำ {dupes} บรรทัด)")
assert numbers and len(numbers) == len(set(numbers))

db = Database(OUT)
db.register(numbers)
cfg, _ = fetcher.load_config(OUT)
cfg["delay_seconds"] = 0
cfg["mode"] = "mock"

skipped_total = 0
for n in numbers:
    records, skipped, history = fetcher.fetch(n, cfg)
    skipped_total += len(skipped)
    assert records, f"{n} ต้องมีข้อมูลจำลอง"
    assert all(r["wbs"] == "19005419" for r in records + history)
    db.add_results(n, records)
    db.add_history(n, history)
    db.mark(n, "done", len(records))

# เพิ่มเคสไม่พบข้อมูล 1 ตัว เพื่อทดสอบรายงาน Missing
db.register(["NOTFOUND_TEST"])
db.mark("NOTFOUND_TEST", "not_found", 0, "ไม่พบในระบบจำลอง")

all_inputs = [*numbers, "NOTFOUND_TEST"]
rows, hist = db.results_for(all_inputs), db.history_for(all_inputs)
missing = db.missing_details(all_inputs)
assert rows and skipped_total and len(missing) == 1
print(f"2) ได้ {len(rows)} process, history {len(hist)} ครั้ง, ข้าม WBS อื่น {skipped_total}, ไม่พบ {len(missing)} ตัว")

# ทดสอบโหมดค้นซ้ำ
assert db.pending_for(all_inputs, mode="new") == ["NOTFOUND_TEST"]
assert "NOTFOUND_TEST" in db.pending_for(all_inputs, mode="fail")
assert len(db.pending_for(all_inputs, mode="all")) == len(all_inputs)
print("3) ตรวจสอบโหมดค้นซ้ำ (new / fail / all) ผ่าน")

# ส่งออก Excel + CSV
trays = {sn: excel_writer.slot(i, 24) for i, sn in enumerate(all_inputs)}
p = excel_writer.export_path(OUT, "Serial")
assert p.parent.name == f"{datetime.now():%m-%d-%y}"
excel_writer.write(p, rows, hist, title="smoke", order=all_inputs, trays=trays, missing=missing)
wb = load_workbook(p)
assert wb.sheetnames[:4] == [
    excel_writer.SUMMARY_SHEET,
    excel_writer.FAIL_SHEET,
    excel_writer.HISTORY_SHEET,
    excel_writer.MISSING_SHEET,
]
csv_path = excel_writer.export_path(OUT, "Serial", suffix=".csv")
excel_writer.write_csv(csv_path, rows, trays=trays)
assert csv_path.exists()
print(f"4) ส่งออก Excel ({len(wb.sheetnames)} ชีท) และ CSV สำเร็จ")

# ทดสอบเจาะดู PROCESS เดียว
proc = Counter(h["process"] for h in hist).most_common(1)[0][0]
p_proc = excel_writer.export_path(OUT, "proc")
excel_writer.write(p_proc, rows, hist, order=all_inputs, trays=trays, process=proc, missing=missing)
wb_proc = load_workbook(p_proc)
assert wb_proc.sheetnames == [f"PROCESS {proc}"[:31]]
print(f"5) ทดสอบโหมดเจาะดู PROCESS '{proc}' ผ่าน")

# สำรองฐานข้อมูล
bak = db.backup()
assert bak.exists()
print(f"6) ทดสอบสำรองฐานข้อมูล (Backup) สำเร็จ: {bak.name}")

db.close()
shutil.rmtree(OUT)
print("\nผ่านทุกข้อ!")
