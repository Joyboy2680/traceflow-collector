"""สร้างรายงาน Excel และ CSV สำหรับ TraceFlow Collector

โครงสร้างชีทในโหมดรายงานเต็ม:
- ชีท "สรุป"             -- ภาพรวม KPI / TRACKING ไม่ตรง / ไม่พบข้อมูล-ผิดพลาด / MODEL / PROCESS (+Yield & กราฟ) / อาการ / STATION
- ชีท "ไม่พบข้อมูล-ผิดพลาด" -- (แสดงเมื่อมีเลขที่ค้นไม่เจอหรือ error) ระบุตำแหน่ง TRAY / ตัวที่ ชัดเจน
- ชีท "Fail ตาม PROCESS"  -- แยกตามสายการผลิต, ตัวที่ผลล่าสุดยัง Fail ขึ้นก่อน, คลิก SERIAL ไป History ได้
- ชีท "History SN"       -- แต่ละ serial: แถวละ PROCESS ตามลำดับที่เข้า + ลำดับผลทุกครั้ง
- ชีทละ MODEL            -- แบ่งกลุ่ม TRACKING, ไฮไลต์แถบแดงถ้า TRACKING ไม่ตรง, กด SERIAL ไป History

โหมดเจาะดู PROCESS เดียว:
- ไฟล์มีแค่ชีท "PROCESS <ชื่อ>" เรียงตามลำดับในไฟล์/สแกน พร้อมสถานะรอบสุดท้ายและเลขที่ไม่พบข้อมูล
"""

from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from datetime import datetime
from itertools import groupby
from pathlib import Path

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from core.config import DEFAULT_TRAY_SIZES

EXPORT_DIR = "Excel"
SUMMARY_SHEET = "สรุป"
MISSING_SHEET = "ไม่พบข้อมูล-ผิดพลาด"
HISTORY_SHEET = "History SN"  # ชื่อชีท Excel ห้ามมี "/"
FAIL_SHEET = "Fail ตาม PROCESS"

TRAY_SIZES = dict(DEFAULT_TRAY_SIZES)

HEADERS = [
    "ลำดับ", "TRACKING", "SERIAL", "TRAY", "ตัวที่", "PROCESS", "เข้า (ครั้ง)", "RESULT",
    "STATION", "LOT", "PASS", "FAIL", "ข้อมูลเพิ่มเติม", "วันที่ดึงข้อมูล",
]
WIDTHS = [7, 15, 24, 7, 7, 16, 12, 10, 18, 12, 8, 8, 42, 20]

PROC_HEADERS = [
    "ลำดับ", "SERIAL", "TRAY", "ตัวที่", "MODEL", "TRACKING", "เข้า (ครั้ง)", "Pass",
    "Fail", "ผลรอบสุดท้าย", "ลำดับผล (เก่า → ใหม่)", "อาการ", "STATION",
]
PROC_WIDTHS = [7, 24, 7, 7, 18, 15, 12, 8, 8, 15, 46, 24, 28]

HIST_HEADERS = [
    "ลำดับ", "SERIAL", "PROCESS", "เข้า (ครั้ง)", "Pass", "Fail", "Not process",
    "ผลล่าสุด", "ลำดับผล (เก่า → ใหม่)", "อาการ", "STATION",
]
HIST_WIDTHS = [7, 24, 24, 12, 8, 8, 12, 12, 46, 24, 28]

FAIL_HEADERS = [
    "ลำดับ", "PROCESS", "SERIAL", "MODEL", "เข้า (ครั้ง)", "Fail", "ผลล่าสุด",
    "ลำดับผล (เก่า → ใหม่)", "อาการ", "STATION",
]
FAIL_WIDTHS = [7, 24, 24, 18, 12, 8, 12, 46, 24, 28]

MISSING_HEADERS = ["ลำดับ", "SERIAL / เลขที่ค้น", "TRAY", "ตัวที่", "สถานะ", "รายละเอียด"]
MISSING_WIDTHS = [7, 30, 8, 8, 16, 48]

# โทนสีองค์กรแบบสะอาด อ่านง่ายทั้งบนจอและตอนพิมพ์
HEAD_FILL = PatternFill("solid", fgColor="1B365D")
HEAD_FONT = Font(bold=True, color="FFFFFF")
BAND_FILL = PatternFill("solid", fgColor="D9E2F3")
BAND_FONT = Font(bold=True, color="1B365D", size=11)
ZEBRA_FILL = PatternFill("solid", fgColor="F7F9FC")
PASS_FILL = PatternFill("solid", fgColor="E2EFDA")
PASS_FONT = Font(bold=True, color="274E13")
FAIL_FILL = PatternFill("solid", fgColor="FFC7CE")
FAIL_FONT = Font(bold=True, color="9C0006")
WARN_FILL = PatternFill("solid", fgColor="FFF2CC")
WARN_FONT = Font(bold=True, color="7F6000")

THIN_SIDE = Side(style="thin", color="D9DEE8")
CELL_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
TOP_LINE = Border(top=Side(style="medium", color="1B365D"), bottom=THIN_SIDE)
LINK_FONT = Font(color="0563C1", underline="single")
CENTER = Alignment(horizontal="center", vertical="center")
LEFT_MID = Alignment(horizontal="left", vertical="center")

INVALID = re.compile(r"[\[\]:*?/\\]")
INVALID_FILE = re.compile(r'[<>:"/\\|?*]')
SHOWN_EXTRA = ("station", "lot", "pass", "fail")

STATUS_TH = {
    "not_found": "ไม่พบข้อมูล",
    "error": "ผิดพลาด",
    "pending": "ยังไม่ได้ค้น",
}


def _is(result, word: str) -> bool:
    return (result or "").strip().lower() == word


def slot(index: int, size: int) -> tuple[int, int]:
    """ลำดับบรรทัด (เริ่ม 0) -> (TRAY, ตัวที่) เริ่มนับที่ 1"""
    tray, i = divmod(index, max(1, int(size)))
    return tray + 1, i + 1


def odd_tracking(records: list[dict]) -> tuple[str | None, dict[str, list[str]]]:
    """หา TRACKING หลัก (ที่มี serial มากที่สุดแบบ deterministic)
    คืน (tracking หลัก, {serial: [tracking ที่ไม่ตรง]})
    """
    by: dict[str, set[str]] = defaultdict(set)
    for r in records:
        by[r["tracking"]].add(r["number"])
    if not by:
        return None, {}
    main = min(by, key=lambda t: (-len(by[t]), str(t)))
    odd: dict[str, list[str]] = {}
    for t, sns in sorted(by.items()):
        if t == main:
            continue
        for sn in sns - by[main]:
            odd.setdefault(sn, []).append(t)
    return main, odd


def compute_kpis(
    records: list[dict],
    history: list[dict],
    missing: list[dict] | None = None,
    trays: dict | None = None,
) -> dict:
    """คำนวณค่า KPI หลักชุดเดียวกับชีทสรุป (ใช้ได้ทั้งใน Excel และ Dashboard ของ GUI)"""
    serials = {r["number"] for r in records}
    source = history or records
    fail_serials = {r["number"] for r in source if _is(r.get("result"), "fail")} & serials
    fpy = (len(serials) - len(fail_serials)) / len(serials) if serials else 0.0
    main, odd = odd_tracking(records) if trays else (None, {})
    return {
        "serials": len(serials),
        "trackings": len({r["tracking"] for r in records}),
        "models": len({r["model"] for r in records}),
        "entries": len(history),
        "fail_events": sum(1 for h in history if _is(h.get("result"), "fail")),
        "fail_serials": len(fail_serials),
        "pass_serials": len(serials) - len(fail_serials),
        "fpy": fpy,
        "main_tracking": main,
        "odd_count": len(odd),
        "missing_count": len(missing or []),
    }


def export_path(folder: str | Path, label: str, suffix: str = ".xlsx") -> Path:
    """สร้างพาธไฟล์ใหม่ทุกครั้งไม่ทับของเดิม: <โฟลเดอร์>/Excel/<MM-DD-YY>/<label>_<วันเวลา><suffix>"""
    label = INVALID_FILE.sub("-", str(label)).strip() or "export"
    now = datetime.now()
    base = Path(folder) / EXPORT_DIR / f"{now:%m-%d-%y}" / f"{label}_{now:%Y%m%d_%H%M%S}"
    path, i = Path(f"{base}{suffix}"), 2
    while path.exists():
        path, i = Path(f"{base}_{i}{suffix}"), i + 1
    return path


def safe_sheet_name(model: str, used: set[str]) -> str:
    r"""ชื่อชีท Excel ห้ามมี []:*?/\ ห้ามยาวเกิน 31 ตัว และห้ามซ้ำ (ไม่สนตัวพิมพ์เล็ก-ใหญ่)"""
    base = (INVALID.sub("-", str(model or "UNKNOWN")).strip() or "UNKNOWN")[:31]
    name, i = base, 2
    while name.lower() in used:
        suffix = f" ({i})"
        name, i = base[: 31 - len(suffix)] + suffix, i + 1
    used.add(name.lower())
    return name


def _setup_print(ws) -> None:
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True


def _style_head(ws, row: int, ncol: int) -> None:
    ws.row_dimensions[row].height = 24
    for col in range(1, ncol + 1):
        cell = ws.cell(row=row, column=col)
        cell.fill, cell.font = HEAD_FILL, HEAD_FONT
        cell.alignment = CENTER
        cell.border = CELL_BORDER


def _style_data_row(ws, row: int, ncol: int, zebra: bool = False) -> None:
    for col in range(1, ncol + 1):
        cell = ws.cell(row=row, column=col)
        cell.border = CELL_BORDER
        if zebra:
            cell.fill = ZEBRA_FILL


def _header(ws, headers: list[str], widths: list[int]) -> None:
    ws.append(headers)
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    _style_head(ws, 1, len(headers))
    ws.freeze_panes = "A2"
    _setup_print(ws)


def _band(ws, text: str, ncol: int) -> None:
    """แถวหัวกลุ่มสีฟ้า คั่นแต่ละกลุ่มให้เห็นชัด"""
    ws.append([text])
    row = ws.max_row
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=ncol)
    for col in range(1, ncol + 1):
        cell = ws.cell(row=row, column=col)
        cell.fill, cell.border = BAND_FILL, TOP_LINE
    cell0 = ws.cell(row=row, column=1)
    cell0.font = BAND_FONT
    cell0.alignment = LEFT_MID
    ws.row_dimensions[row].height = 22


def _color_result(cell) -> None:
    low = (cell.value or "").strip().lower()
    if low == "pass":
        cell.fill = PASS_FILL
        cell.font = PASS_FONT
        cell.alignment = CENTER
    elif low == "fail":
        cell.fill = FAIL_FILL
        cell.font = FAIL_FONT
        cell.alignment = CENTER
    elif low in ("not process", "ยังไม่เข้า", "ไม่พบข้อมูล", "ไม่พบในระบบ", "ผิดพลาด"):
        cell.fill = WARN_FILL
        cell.font = WARN_FONT
        cell.alignment = CENTER


# --------------------------------------------------------------------
# ชีท MODEL / History / Fail / Missing / Process
# --------------------------------------------------------------------


def _model_sheet(ws, rows, entries, anchors, trays, main) -> None:
    _header(ws, HEADERS, WIDTHS)
    for tracking, group in groupby(rows, key=lambda r: r["tracking"]):
        group = list(group)
        serials = list(dict.fromkeys(r["number"] for r in group))
        fails = sum(1 for r in group if _is(r["result"], "fail"))
        odd = bool(trays) and main is not None and tracking != main
        where = ", ".join(f"TRAY {trays[s][0]} ตัวที่ {trays[s][1]}" for s in serials if s in trays)
        _band(
            ws,
            f"TRACKING  {tracking}   ·   {len(serials)} serial   ·   "
            f"{len(group)} process   ·   Fail {fails}"
            + (f"   ·   ⚠ ไม่ตรง TRACKING หลัก {main} -- อยู่ที่ {where}" if odd else ""),
            len(HEADERS),
        )
        if odd:
            for col in range(1, len(HEADERS) + 1):
                ws.cell(row=ws.max_row, column=col).fill = FAIL_FILL

        for i, r in enumerate(group, start=1):
            extra = r.get("extra") or {}
            rest = " | ".join(
                f"{k}: {v}"
                for k, v in extra.items()
                if k not in SHOWN_EXTRA and v not in (None, "")
            )
            tray, at = trays.get(r["number"], (None, None))
            ws.append(
                [
                    i, tracking, r["number"], tray, at, r["process"],
                    entries.get((r["number"], r["process"])) or None, r["result"],
                    extra.get("station"), extra.get("lot"), extra.get("pass"),
                    extra.get("fail"), rest, r["fetched_at"],
                ]
            )
            row_idx = ws.max_row
            _style_data_row(ws, row_idx, len(HEADERS), zebra=(i % 2 == 0))
            for col in (1, 4, 5, 7):
                ws.cell(row=row_idx, column=col).alignment = CENTER
            _color_result(ws.cell(row=row_idx, column=8))
            _link(ws.cell(row=row_idx, column=3), anchors)


def _runs(results: list[str]) -> str:
    """["Fail", "Fail", "Pass"] -> "Fail ×2 → Pass" """
    return " → ".join(
        f"{r} ×{n}" if n > 1 else r
        for r, n in ((r, len(list(g))) for r, g in groupby(results))
    )


def _line_order(history: list[dict]) -> dict[str, float]:
    """ลำดับ PROCESS ตามสายการผลิต = ตำแหน่งเฉลี่ยที่แต่ละ serial เข้า process นั้นครั้งแรก"""
    pos: dict[str, list[int]] = defaultdict(list)
    for _, group in groupby(history, key=lambda h: h["number"]):
        for i, process in enumerate(dict.fromkeys(h["process"] for h in group)):
            pos[process].append(i)
    return {p: sum(v) / len(v) for p, v in pos.items()}


def _entries(hs: list[dict]):
    """การเข้า process เดียวกันหลายครั้ง -> (ผลแต่ละครั้ง, นับตามผล, อาการ, station)"""
    results = [h["result"] or "-" for h in hs]
    symptoms = Counter(h.get("symptom") for h in hs if h.get("symptom"))
    return (
        results,
        Counter(r.lower() for r in results),
        ", ".join(f"{s} ×{c}" if c > 1 else s for s, c in symptoms.items()) or None,
        ", ".join(dict.fromkeys(h["station"] for h in hs if h["station"])),
    )


def _link(cell, anchors: dict[str, int]) -> None:
    if cell.value in anchors:
        cell.hyperlink = f"#'{HISTORY_SHEET}'!A{anchors[cell.value]}"
        cell.font = LINK_FONT


def _missing_sheet(ws, missing: list[dict], trays: dict) -> None:
    """ชีทแสดงเลขที่ค้นไม่เจอข้อมูลหรือเกิดข้อผิดพลาด (ไม่ตกหล่นจากรายงาน)"""
    _header(ws, MISSING_HEADERS, MISSING_WIDTHS)
    _band(ws, f"รายการที่ไม่พบข้อมูลในระบบ / เกิดข้อผิดพลาด — {len(missing)} ตัว", len(MISSING_HEADERS))
    for i, item in enumerate(missing, start=1):
        sn = item["number"]
        tray, at = trays.get(sn, (item.get("tray"), item.get("slot")))
        st_label = STATUS_TH.get(item.get("status", ""), item.get("status", ""))
        ws.append([i, sn, tray, at, st_label, item.get("note") or ""])
        row_idx = ws.max_row
        _style_data_row(ws, row_idx, len(MISSING_HEADERS), zebra=(i % 2 == 0))
        for col in (1, 3, 4):
            ws.cell(row=row_idx, column=col).alignment = CENTER
        _color_result(ws.cell(row=row_idx, column=5))
    ws.auto_filter.ref = f"A1:{get_column_letter(len(MISSING_HEADERS))}{ws.max_row}"


def _fail_sheet(ws, history: list[dict], anchors: dict[str, int]) -> None:
    """แต่ละ PROCESS ที่มี Fail -> serial ที่เคย Fail ที่นั่น โดยตัวที่ยัง Fail อยู่ขึ้นก่อน"""
    _header(ws, FAIL_HEADERS, FAIL_WIDTHS)
    by = defaultdict(lambda: defaultdict(list))
    for h in history:
        by[h["process"]][h["number"]].append(h)
    order = _line_order(history)
    for process in sorted(by, key=order.get):
        failed = [
            (s, hs, *_entries(hs))
            for s, hs in by[process].items()
            if any(_is(h["result"], "fail") for h in hs)
        ]
        if not failed:
            continue
        failed.sort(key=lambda f: (not _is(f[2][-1], "fail"), -f[3]["fail"]))
        still = sum(1 for f in failed if _is(f[2][-1], "fail"))
        _band(
            ws,
            f"{process}   ·   Fail {sum(f[3]['fail'] for f in failed)} ครั้ง   ·   "
            f"{len(failed)} serial   ·   "
            + (f"ผลล่าสุดยัง Fail {still} serial" if still else "ผ่านแล้วทุกตัว"),
            len(FAIL_HEADERS),
        )
        for i, (serial, hs, results, n, symptoms, stations) in enumerate(failed, start=1):
            ws.append(
                [
                    i, process, serial, ", ".join(dict.fromkeys(h["model"] for h in hs)),
                    len(hs), n["fail"], results[-1], _runs(results), symptoms, stations,
                ]
            )
            row = ws.max_row
            _style_data_row(ws, row, len(FAIL_HEADERS), zebra=(i % 2 == 0))
            for col in (1, 5, 6):
                ws.cell(row=row, column=col).alignment = CENTER
            ws.cell(row=row, column=6).font = FAIL_FONT
            _color_result(ws.cell(row=row, column=7))
            _link(ws.cell(row=row, column=3), anchors)
    if ws.max_row == 1:
        ws.append(["ไม่มี PROCESS ไหน Fail"])
    ws.auto_filter.ref = f"A1:{get_column_letter(len(FAIL_HEADERS))}{ws.max_row}"


def _history_sheet(ws, history: list[dict], trays: dict) -> dict[str, int]:
    """แต่ละ serial: แถวละ PROCESS ตามลำดับที่เข้า พร้อมคืน {serial: แถวหัวกลุ่ม}"""
    _header(ws, HIST_HEADERS, HIST_WIDTHS)
    anchors: dict[str, int] = {}
    for serial, group in groupby(history, key=lambda h: h["number"]):
        group = list(group)
        anchors[serial] = ws.max_row + 1
        procs: dict[str, list[dict]] = {}
        for h in group:
            procs.setdefault(h["process"], []).append(h)
        failed = [p for p, hs in procs.items() if any(_is(h["result"], "fail") for h in hs)]
        fails = sum(1 for h in group if _is(h["result"], "fail"))
        join = lambda key: ", ".join(dict.fromkeys(str(h[key]) for h in group if h[key]))
        where = f"   ·   TRAY {trays[serial][0]} ตัวที่ {trays[serial][1]}" if serial in trays else ""
        _band(
            ws,
            f"SERIAL  {serial}{where}   ·   MODEL {join('model')}   ·   TRACKING {join('tracking')}   ·   "
            f"เข้า {len(group)} ครั้ง   ·   "
            + (f"Fail {fails} ครั้ง ที่ {', '.join(failed)}" if failed else "ไม่เคย Fail"),
            len(HIST_HEADERS),
        )

        for i, (process, hs) in enumerate(procs.items(), start=1):
            results, n, symptoms, stations = _entries(hs)
            ws.append(
                [
                    i, serial, process, len(hs), n["pass"] or None, n["fail"] or None,
                    n["not process"] or None, results[-1], _runs(results), symptoms, stations,
                ]
            )
            row = ws.max_row
            _style_data_row(ws, row, len(HIST_HEADERS), zebra=(i % 2 == 0))
            for col in (1, 4, 5, 6, 7):
                ws.cell(row=row, column=col).alignment = CENTER
            if n["fail"]:
                ws.cell(row=row, column=3).font = FAIL_FONT
                ws.cell(row=row, column=6).fill = FAIL_FILL
                ws.cell(row=row, column=6).font = FAIL_FONT
            _color_result(ws.cell(row=row, column=8))
    ws.auto_filter.ref = f"A1:{get_column_letter(len(HIST_HEADERS))}{ws.max_row}"
    return anchors


def _process_sheet(ws, process, history, serials, trays, odd, missing=()) -> None:
    """เจาะดู PROCESS เดียว: ทุก serial ตามลำดับในไฟล์/สแกน รวมถึงรายการที่ยังไม่เข้าหรือพบปัญหา"""
    _header(ws, PROC_HEADERS, PROC_WIDTHS)
    by = defaultdict(list)
    for h in history:
        if h["process"] == process:
            by[h["number"]].append(h)

    missing_map = {m["number"]: m for m in (missing or [])}
    all_sns = list(dict.fromkeys([*serials, *(m["number"] for m in (missing or []))]))

    def status_of(sn: str) -> str:
        if by[sn]:
            return by[sn][-1]["result"] or "-"
        if sn in missing_map:
            return STATUS_TH.get(missing_map[sn].get("status", ""), "ไม่พบในระบบ")
        return "ยังไม่เข้า"

    last = Counter(status_of(s) for s in all_sns)
    _band(
        ws,
        f"{process}   ·   {len(all_sns)} serial   ·   "
        + "   ·   ".join(
            f"ผลรอบสุดท้าย {k} {v}" if k not in ("ยังไม่เข้า", "ไม่พบข้อมูล", "ผิดพลาด") else f"{k} {v}"
            for k, v in last.items()
        ),
        len(PROC_HEADERS),
    )
    for i, sn in enumerate(all_sns, start=1):
        hs = by.get(sn, [])
        tray, at = trays.get(sn, (None, None))
        if hs:
            results, n, symptoms, stations = _entries(hs)
            join = lambda key: ", ".join(dict.fromkeys(str(h[key]) for h in hs if h[key]))
            ws.append(
                [
                    i, sn, tray, at, join("model"), join("tracking"), len(hs),
                    n["pass"] or None, n["fail"] or None, results[-1],
                    _runs(results), symptoms, stations,
                ]
            )
        else:
            st = status_of(sn)
            note = missing_map[sn].get("note", "") if sn in missing_map else ""
            ws.append([i, sn, tray, at, None, None, 0, None, None, st, None, note or None, None])
        row = ws.max_row
        _style_data_row(ws, row, len(PROC_HEADERS), zebra=(i % 2 == 0))
        for col in (1, 3, 4, 7, 8, 9):
            ws.cell(row=row, column=col).alignment = CENTER
        _color_result(ws.cell(row=row, column=10))
        if sn in odd:
            ws.cell(row=row, column=6).fill = FAIL_FILL
    ws.auto_filter.ref = f"A1:{get_column_letter(len(PROC_HEADERS))}{ws.max_row}"


# --------------------------------------------------------------------
# ชีทสรุป
# --------------------------------------------------------------------


def _section(ws, title: str, headers: list[str], rows: list[list]) -> int:
    """เพิ่มหัวข้อ + ตารางพร้อมเส้นขอบ; คืนหมายเลขแถวหัวตาราง"""
    ws.append([])
    ws.append([title])
    ws.cell(row=ws.max_row, column=1).font = Font(bold=True, size=13, color="1B365D")
    ws.append(headers)
    head = ws.max_row
    _style_head(ws, head, len(headers))
    for idx, r in enumerate(rows, start=1):
        ws.append(r)
        _style_data_row(ws, ws.max_row, len(headers), zebra=(idx % 2 == 0))
    return head


def _summary(ws, sheets, records, history, title, trays, main, odd, missing) -> None:
    _setup_print(ws)
    for col, width in zip("ABCDEFGHIJ", [36, 26, 12, 12, 12, 12, 12, 13, 14, 14]):
        ws.column_dimensions[col].width = width
    ws.append([f"TraceFlow Collector — {title}" if title else "TraceFlow Collector"])
    ws.cell(row=1, column=1).font = Font(bold=True, size=16, color="1B365D")
    ws.append([f"ส่งออกเมื่อ {datetime.now():%Y-%m-%d %H:%M:%S}"])
    ws.cell(row=2, column=1).font = Font(color="6B7280")

    # ---- ภาพรวม KPI
    kpi_data = compute_kpis(records, history, missing=missing, trays=trays)
    kpis = [
        ("SERIAL", kpi_data["serials"]),
        ("TRACKING", kpi_data["trackings"]),
        ("MODEL", len(sheets)),
        ("เข้า process ทั้งหมด (ครั้ง)", kpi_data["entries"]),
        ("Fail ทั้งหมด (ครั้ง)", kpi_data["fail_events"]),
        ("SERIAL ที่เคย Fail", kpi_data["fail_serials"]),
        ("ไม่พบข้อมูล / ผิดพลาด", kpi_data["missing_count"]),
        ("First Pass Yield (ไม่เคย Fail เลย)", kpi_data["fpy"]),
    ]
    head = _section(ws, "ภาพรวม", ["หัวข้อ", "ค่า"], kpis)
    for offset in range(1, len(kpis)):
        ws.cell(row=head + offset, column=2).number_format = "#,##0"
    ws.cell(row=head + len(kpis), column=2).number_format = "0.0%"

    # ---- TRACKING ไม่ตรง (เฉพาะ export จากไฟล์ .txt)
    if trays and main is not None:
        models = defaultdict(set)
        for r in records:
            models[r["number"]].add(r["model"])
        rows = [
            [sn, *trays.get(sn, (None, None)), ", ".join(odd[sn]), ", ".join(sorted(models[sn]))]
            for sn in sorted(odd, key=lambda s: trays.get(s, (10**9, 0)))
        ]
        head = _section(
            ws,
            f"TRACKING ไม่ตรง (TRACKING หลัก {main}) — {len(rows)} ตัว",
            ["SERIAL", "TRAY", "ตัวที่", "TRACKING", "MODEL"],
            rows or [["ทุกตัวตรง TRACKING หลัก", None, None, None, None]],
        )
        for i in range(1, len(rows) + 1):
            ws.cell(row=head + i, column=1).font = FAIL_FONT

    # ---- ไม่พบข้อมูล / ผิดพลาด (ถ้ามี)
    if missing:
        m_rows = [
            [
                m["number"],
                *trays.get(m["number"], (m.get("tray"), m.get("slot"))),
                STATUS_TH.get(m.get("status", ""), m.get("status", "")),
                m.get("note") or "",
            ]
            for m in missing[:20]
        ]
        head = _section(
            ws,
            f"ไม่พบข้อมูล / ผิดพลาด — {len(missing)} ตัว"
            + (" (แสดง 20 ตัวแรก — ดูครบในชีทไม่พบข้อมูล-ผิดพลาด)" if len(missing) > 20 else ""),
            ["SERIAL", "TRAY", "ตัวที่", "สถานะ", "รายละเอียด"],
            m_rows,
        )
        for i in range(1, len(m_rows) + 1):
            _color_result(ws.cell(row=head + i, column=4))

    # ---- แยกตาม MODEL
    rows = []
    for model, name, mrows in sheets:
        results = [(r["result"] or "").lower() for r in mrows]
        rows.append(
            [
                model, name, len({r["tracking"] for r in mrows}),
                len({r["number"] for r in mrows}), len(mrows),
                results.count("pass"), results.count("fail"),
            ]
        )
    head = _section(
        ws,
        "แยกตาม MODEL (ผลล่าสุด)",
        ["MODEL", "ชีท", "TRACKING", "SERIAL", "PROCESS", "Pass", "Fail"],
        rows,
    )
    for i, (_, name, _) in enumerate(sheets, start=1):
        cell = ws.cell(row=head + i, column=2)
        cell.hyperlink, cell.font = f"#'{name}'!A1", LINK_FONT

    if not history:
        return

    # ---- แยกตาม PROCESS (จาก History) -- เรียงตามสายการผลิต + % Pass (Yield)
    per = defaultdict(lambda: {"serials": Counter(), "pass": 0, "fail": 0})
    for h in history:
        p = per[h["process"]]
        p["serials"][h["number"]] += 1
        p["pass"] += _is(h["result"], "pass")
        p["fail"] += _is(h["result"], "fail")
    rows = []
    order = _line_order(history)
    for process, p in sorted(per.items(), key=lambda kv: order[kv[0]]):
        entries_cnt = sum(p["serials"].values())
        rows.append(
            [
                process,
                len(p["serials"]),
                entries_cnt,
                p["pass"],
                p["fail"],
                p["pass"] / entries_cnt if entries_cnt else 0,
                p["fail"] / entries_cnt if entries_cnt else 0,
                sum(1 for n in p["serials"].values() if n > 1),
                max(p["serials"].values()),
            ]
        )
    head = _section(
        ws,
        "แยกตาม PROCESS (จาก History)",
        [
            "PROCESS", "SERIAL", "เข้า (ครั้ง)", "Pass", "Fail",
            "% Pass", "% Fail", "SERIAL เข้าซ้ำ", "สูงสุด (ครั้ง)",
        ],
        rows,
    )
    for i in range(1, len(rows) + 1):
        ws.cell(row=head + i, column=6).number_format = "0.0%"
        ws.cell(row=head + i, column=7).number_format = "0.0%"
        if rows[i - 1][4]:
            ws.cell(row=head + i, column=5).font = FAIL_FONT

    chart = BarChart()
    chart.title = "จำนวน Fail แยกตาม PROCESS"
    chart.y_axis.title = "ครั้ง"
    chart.legend = None
    chart.add_data(
        Reference(ws, min_col=5, min_row=head, max_row=head + len(rows)),
        titles_from_data=True,
    )
    chart.set_categories(Reference(ws, min_col=1, min_row=head + 1, max_row=head + len(rows)))
    chart.width, chart.height = 20, 10
    ws.add_chart(chart, f"K{head}")

    # ---- อาการที่เจอบ่อย
    fails = [h for h in history if _is(h["result"], "fail")]
    symptoms = defaultdict(set)
    counts = Counter()
    for h in fails:
        key = (h.get("symptom") or "(ไม่ระบุ)", h["process"])
        counts[key] += 1
        symptoms[key].add(h["number"])
    _section(
        ws,
        "อาการที่เจอบ่อย (Fail) — 15 อันดับแรก",
        ["อาการ", "PROCESS", "ครั้ง", "SERIAL"],
        [[s, p, n, len(symptoms[(s, p)])] for (s, p), n in counts.most_common(15)],
    )

    # ---- STATION ที่ Fail บ่อย
    stations = Counter((h["station"] or "(ไม่ระบุ)", h["process"]) for h in fails)
    _section(
        ws,
        "STATION ที่ Fail บ่อย — 10 อันดับแรก",
        ["STATION", "PROCESS", "Fail (ครั้ง)"],
        [[s, p, n] for (s, p), n in stations.most_common(10)],
    )


def in_file_order(rows: list[dict], order: list[str] | tuple[str, ...], *group_keys: str) -> list[dict]:
    """เรียงแถวตามลำดับ serial ในไฟล์ .txt ที่ผู้ใช้ใส่เข้ามา"""
    rank = {sn: i for i, sn in enumerate(order)}
    far = len(rank)
    return sorted(rows, key=lambda r: (*(r[k] for k in group_keys), rank.get(r["number"], far)))


def tidy(folder: str | Path) -> int:
    """ย้ายไฟล์ที่เคยส่งออกกองอยู่ใน Excel/ เข้าโฟลเดอร์ตามวันที่ของไฟล์"""
    root = Path(folder) / EXPORT_DIR
    if not root.is_dir():
        return 0
    moved = 0
    for f in sorted(root.glob("*.*")):
        if not f.is_file():
            continue
        day = root / f"{datetime.fromtimestamp(f.stat().st_mtime):%m-%d-%y}"
        day.mkdir(exist_ok=True)
        target, i = day / f.name, 2
        while target.exists():
            target, i = day / f"{f.stem}_{i}{f.suffix}", i + 1
        try:
            f.rename(target)
            moved += 1
        except OSError:
            continue
    return moved


def write_csv(path: str | Path, records: list[dict], trays: dict | None = None) -> Path:
    """ส่งออกข้อมูลผลลัพธ์เป็นไฟล์ CSV (UTF-8 BOM เพื่อเปิดภาษาไทยใน Excel ได้ทันที)"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    trays = trays or {}
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "MODEL", "TRACKING", "SERIAL", "TRAY", "SLOT", "PROCESS",
            "RESULT", "STATION", "LOT", "PASS", "FAIL", "FETCHED_AT",
        ])
        for r in records:
            extra = r.get("extra") or {}
            tray, at = trays.get(r["number"], ("", ""))
            writer.writerow([
                r.get("model", ""),
                r.get("tracking", ""),
                r.get("number", ""),
                tray,
                at,
                r.get("process", ""),
                r.get("result", ""),
                extra.get("station", ""),
                extra.get("lot", ""),
                extra.get("pass", ""),
                extra.get("fail", ""),
                r.get("fetched_at", ""),
            ])
    return path


def write(
    path: str | Path,
    records: list[dict],
    history=(),
    title: str = "",
    order=(),
    trays: dict | None = None,
    process: str | None = None,
    missing=(),
) -> Path:
    """สร้างไฟล์ Excel รายงานฉบับสมบูรณ์จากข้อมูลใน Database"""
    path = Path(path)
    trays = trays or {}
    missing = list(missing or [])
    main, odd = odd_tracking(records) if trays else (None, {})
    serials = list(dict.fromkeys(r["number"] for r in in_file_order(records, order)))
    records = in_file_order(records, order, "model", "tracking")
    history = in_file_order(list(history), order)
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = Counter((h["number"], h["process"]) for h in history)

    wb = Workbook()
    if process:
        ws = wb.active
        ws.title = safe_sheet_name(f"PROCESS {process}", set())
        _process_sheet(ws, process, history, serials, trays, odd, missing=missing)
        wb.save(path)
        return path

    summary = wb.active
    summary.title = SUMMARY_SHEET
    anchors: dict[str, int] = {}
    if history:
        fail_ws = wb.create_sheet(FAIL_SHEET)
        anchors = _history_sheet(wb.create_sheet(HISTORY_SHEET), history, trays)
        _fail_sheet(fail_ws, history, anchors)
    if missing:
        _missing_sheet(wb.create_sheet(MISSING_SHEET), missing, trays)

    used = {
        SUMMARY_SHEET.lower(),
        HISTORY_SHEET.lower(),
        FAIL_SHEET.lower(),
        MISSING_SHEET.lower(),
    }
    sheets = []
    for model, rows in groupby(records, key=lambda r: r["model"]):
        rows = list(rows)
        name = safe_sheet_name(model, used)
        _model_sheet(wb.create_sheet(name), rows, entries, anchors, trays, main)
        sheets.append((model, name, rows))
    _summary(summary, sheets, records, history, title, trays, main, odd, missing)
    wb.save(path)
    return path
