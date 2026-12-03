"""Auto SIIX Engine (เทียบเท่า AutoSIIXTool v40 web ครบทั้ง 4 งาน)

รองรับการทำงานผ่าน Chrome/Edge (Playwright) โดยหาช่องและปุ่มจากโครงสร้าง DOM จริง:
1. Production — Trace Record (/traceability/traceRecord) + Auto-Verify (/traceability/trace#1)
2. Production — Trace Analysis / Rework 13 ขั้น (/traceability/analysis)
3. Engineer   — Cancel SN (/traceability/snCancel)
4. Engineer   — Trace Analysis ดินสอ -> Update (/traceability/analysis)

รองรับโหมด mock สำหรับทดสอบสายงานอัตโนมัติ (pytest) และไม่บันทึกรหัสผ่านลงดิสก์เด็ดขาด
"""

from __future__ import annotations

import csv
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

# --------------------------------------------------------------------
# ค่าคงที่และ Selector ตรงตามหน้าเว็บ Traceability (v40 web)
# --------------------------------------------------------------------

DEFAULT_BASE_URL = "http://10.0.210.9"
SN_CANCEL_PATH = "/traceability/snCancel"
TRACE_RECORD_PATH = "/traceability/traceRecord"
ANALYSIS_PATH = "/traceability/analysis"
TRACE_INQUIRY_PATH = "/traceability/trace#1"

BROWSER_CHANNELS = ("chrome", "msedge")
BROWSER_WIDTH = 1280
BROWSER_HEIGHT = 800

ACTION_TIMEOUT_MS = 10_000
PAGE_LOAD_TIMEOUT = 20.0
LOGIN_TIMEOUT = 15.0
MANUAL_LOGIN_TIMEOUT = 120.0
RESULT_TIMEOUT = 15.0
ACK_GRACE = 0.5
BETWEEN_SERIAL_WAIT = 0.0
POLL = 0.02

SERIAL_LENGTH = 18
ANA_SCAN_FILE = "scan_serial.txt"
TRAY_SIZE = 24
PROC_FROM_WEB = "(ตามที่เลือกไว้ในเว็บ)"

DEFAULT_PROCESSES = (
    "DISPENSING SEALANT",
    "UV CURING",
    "AOI SEALANT",
    "TIGHTNESS TEST",
    "BAD PART SEPARATION",
)

# Selectors — Login / Dialog / Cancel SN
SEL_SERIAL_INPUT = 'input[placeholder="Scan or enter Serial..."]'
XPATH_PROCESS_COMBO = "xpath=//p[normalize-space()='Process']/following-sibling::div//div[@role='combobox']"
SEL_OPTION = 'ul[role="listbox"] li[role="option"]'
SEL_MODE_BTN = 'button[value="{}"]'
SEL_DIALOG = '[role="dialog"]:visible, [role="alertdialog"]:visible, .swal2-popup:visible'
SEL_PASSWORD = 'input[type="password"]'
SEL_USER_INPUT = (
    'input:visible:not([type="password"]):not([type="hidden"])'
    ':not([type="checkbox"]):not([type="radio"]):not([type="submit"]):not([type="button"])'
)

RE_LOGIN_BTN = re.compile(r"log\s*in|sign\s*in|เข้าสู่ระบบ", re.I)
RE_ALREADY = re.compile(r"already", re.I)
RE_SUCCESS = re.compile(r"^\s*cancell?ed\b", re.I)
RE_CONFIRM_BTN = re.compile(r"^\s*(yes|confirm|ยืนยัน|ใช่)", re.I)
RE_ACK_BTN = re.compile(r"^\s*(ok|close|ตกลง|ปิด)\s*$", re.I)

# Selectors — Trace Record (Production)
SEL_TRACK_INPUT = 'input[placeholder="Scan or Enter Tracking..."]'
SEL_SN_INPUT = 'input[placeholder="Scan serial number..."]'
XPATH_LOT_INPUT = "xpath=//p[normalize-space()='Lot']/following-sibling::div//input"
XPATH_TRACE_PROCESS = (
    "xpath=//p[normalize-space()='Job Configuration']"
    "/ancestor::div[contains(@class,'MuiCard-root')][1]"
    "//p[normalize-space()='Process']/following-sibling::div//div[@role='combobox']"
)
XPATH_NEW_BTN = (
    "xpath=//input[@placeholder='Scan or Enter Tracking...']"
    "/ancestor::div[contains(@class,'MuiGrid-container')][1]//button"
)
XPATH_SN_SWITCH = (
    "xpath=//input[@placeholder='Scan serial number...']"
    "/ancestor::div[contains(@class,'MuiGrid-container')][1]"
    "//span[contains(@class,'MuiSwitch-root')]//input[@type='checkbox']"
)

RE_TRACKING = re.compile(r"^\d{4,}-\d{1,6}$")
RE_OTHER_TRACKING = re.compile(r"transition not allowed.*?tracking\s*([0-9]+)\s*(?:\u2192|->|to)\s*([0-9]+)", re.I | re.S)
RE_LIMIT = re.compile(r"already passed limit.*?for process\s*([A-Za-z0-9 _\-]+?)\s*(?:OK)?$", re.I | re.S)
RE_NO_SPEC = re.compile(r"no sn specification", re.I)
RETRY_KINDS = ("TIMEOUT", "NG")
RE_TRACE_NG = re.compile(r"fail|error|invalid|duplicate|not\s|mismatch|ng\b", re.I)
TRACE_INFO_LABELS = ("Station Name", "IP", "Employee", "Status", "Start Date")

# Selectors — Trace Inquiry (Auto Verify)
API_INQUIRY = "trace-data-inquiry"
RE_SERIAL_LABEL = re.compile(r"^\s*serial\s*\*?\s*$", re.I)
RE_INQUIRY_TAB = re.compile(r"trace\s*inquiry", re.I)
VERIFY_DAYS_BACK = 180
VERIFY_TIMEOUT_MS = 30_000

# Selectors — Trace Analysis & Rework (13 ขั้น)
RE_ANA_SERIAL_LABEL = re.compile(r"^\s*serial\s*\*?\s*$", re.I)
SEL_ANA_PENCIL = 'button[aria-label="Update Analyze Result"]'
SEL_ANA_REWORK = 'button[aria-label="Create Rework Record"]'
SEL_ANA_SEARCH = 'button:has-text("Search")'
RE_ANA_UPDATE_BTN = re.compile(r"update", re.I)
RE_ANA_CANCEL_BTN = re.compile(r"^\s*cancel\s*$", re.I)
RE_ANA_DIALOG_TITLE = re.compile(r"update\s*analyze\s*result", re.I)
ANA_DAYS_BACK = 180
ANA_SEARCH_TIMEOUT = 25.0
ANA_SETTLE = 3.0
ANA_DIALOG_TIMEOUT = 12.0

SEL_AF_BTN = 'button:has-text("Analyze Fail Before Process")'
SEL_AF_SN = 'input[placeholder="Enter S/N..."]'
SEL_AF_MSG = 'textarea[placeholder="Enter error message..."]'
RE_AF_GO = re.compile(r"analyze\s*fail", re.I)
RE_RW_CREATE = re.compile(r"^\s*create\s*rework\s*$", re.I)
RE_RW_DIALOG = re.compile(r"create\s*rework\s*record", re.I)
RE_AF_DIALOG = re.compile(r"analyze\s*fail\s*before\s*process", re.I)
SEL_RW_PENCIL = 'button[aria-label="Update Result After Rework"]'
RE_RW_RESULT_DIALOG = re.compile(r"update\s*result\s*after\s*rework", re.I)
RE_RW_PASS_BTN = re.compile(r"pass", re.I)
SEL_RW_RELOAD = 'button[title="Reload Data"]'

RW_GRID_TIMEOUT = 15.0
RW_MAX_ROWS = 20
RW_OPTION_TIMEOUT = 8000
RW_RELOAD_SETTLE = 0.6
RW_CLICK_TIMEOUT = 2500
RW_FILL_TIMEOUT = 2500

ANA_RW_FIELDS = ("Position", "Defect Symptom", "Rework Action")
RW_ERROR_MSG = "NG DISPENSING"
RW_POSITION = "Cover"
RW_DEFECT = "Glue drop"
RW_ACTION = "Re-Work"
RW_ACTION_OPTIONS = ("Re-Work", "Re-Touch")
RW_DEFECT_OPTIONS = (
    "Glue drop",
    "Solder ball",
    "Solder De-wetting",
    "Solder not melt",
    "Solder short",
    "Insufficient solder",
    "Exceed solder",
    "No solder",
    "Blow hole",
    "Mis-alignment",
    "Component Lifted",
    "Chip manhattan",
    "Lifted lead",
    "Missing part",
    "Chip up side down",
    "Part slant",
    "Part over",
    "Wrong direction",
    "Wrong Polarity",
    "Glue dirty",
    "Serial fade",
    "Serial wrong position",
    "Serial wrong data",
    "Serial grade NG",
    "Flux Drop",
    "PCB Crack",
    "Void over",
    "Lead Gold plate dirty",
    "Foreign",
    "Adjust mount X-Y offset",
    "DISTANCE ERROR",
    "Defect Part Crack",
    "Part Crack",
    "Wrong Component",
    "MES ERROR",
    "Glue not complete",
)

# --------------------------------------------------------------------
# JS Snippets (ตรงตามหน้าเว็บ MUI DataGrid ของระบบ Traceability)
# --------------------------------------------------------------------

JS_INQUIRY = """async ({url, body, headers, serial, start, end}) => {
    let b = {};
    try { b = JSON.parse(body || '{}'); } catch (e) { b = {}; }
    for (const k of ['serial', 'panelSerial', 'serialAssy']) if (k in b) b[k] = '';
    b.serial = serial;
    if ('startDate' in b) b.startDate = start;
    if ('endDate' in b) b.endDate = end;
    const h = Object.assign({'Content-Type': 'application/json'}, headers || {});
    const tok = localStorage.getItem('accessToken');
    if (tok) h['Authorization'] = 'Bearer ' + tok;
    let r;
    try {
        r = await fetch(url, {method: 'POST', headers: h, body: JSON.stringify(b), credentials: 'include'});
    } catch (e) { return {status: -1, error: String(e)}; }
    if (!r.ok) return {status: r.status};
    try { return {rows: await r.json()}; } catch (e) { return {status: -2}; }
}"""

JS_ANA_STATE = """() => {
    const g = document.querySelector('[role="grid"]');
    const shown = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
    const dlg = [...document.querySelectorAll('[role="dialog"], [role="alertdialog"], .swal2-popup')].some(shown);
    const heads = {};
    if (g) g.querySelectorAll('[role="columnheader"]').forEach(h => {
        heads[h.getAttribute('aria-colindex')] = h.textContent.trim().toLowerCase();
    });
    const rows = [];
    if (g) g.querySelectorAll('[role="row"][aria-rowindex]').forEach(r => {
        if (r.querySelector('[role="columnheader"]')) return;
        const o = {rowindex: r.getAttribute('aria-rowindex')};
        r.querySelectorAll('[role="gridcell"]').forEach(c => {
            const k = heads[c.getAttribute('aria-colindex')];
            if (k) o[k] = (c.getAttribute('title') || c.textContent || '').trim();
        });
        o.pencil = !!r.querySelector('button[aria-label="Update Analyze Result"]');
        rows.push(o);
    });
    return {
        count: g ? parseInt(g.getAttribute('aria-rowcount') || '0') : -1,
        rows: rows,
        dialog: dlg,
        busy: !!(g && (g.querySelector('.MuiDataGrid-loadingOverlay') || g.querySelector('[role="progressbar"]')))
    };
}"""

JS_RW_ROOT_IDX = """() => {
    const roots = [...document.querySelectorAll('.MuiDataGrid-root')];
    for (let i = 0; i < roots.length; i++) {
        const h = [...roots[i].querySelectorAll('[role="columnheader"]')]
            .map(e => e.textContent.trim().toLowerCase());
        if (h.includes('before') && h.includes('after')) return i;
    }
    return -1;
}"""

JS_RW_BUSY = """(i) => {
    const r = document.querySelectorAll('.MuiDataGrid-root')[i];
    if (!r) return false;
    return !!(r.querySelector('.MuiDataGrid-loadingOverlay') || r.querySelector('[role="progressbar"]'));
}"""

JS_RW_GRID = """() => {
    let g = null;
    for (const x of document.querySelectorAll('[role="grid"]')) {
        const h = [...x.querySelectorAll('[role="columnheader"]')]
            .map(e => e.textContent.trim().toLowerCase());
        if (h.includes('before') && h.includes('after')) { g = x; break; }
    }
    if (!g) return {found: false, rows: []};
    const heads = {};
    g.querySelectorAll('[role="columnheader"]').forEach(h => {
        heads[h.getAttribute('aria-colindex')] = h.textContent.trim().toLowerCase();
    });
    const rows = [];
    g.querySelectorAll('[role="row"][aria-rowindex]').forEach(r => {
        if (r.querySelector('[role="columnheader"]')) return;
        const o = {rowindex: r.getAttribute('aria-rowindex')};
        r.querySelectorAll('[role="gridcell"]').forEach(c => {
            const k = heads[c.getAttribute('aria-colindex')];
            if (k) o[k] = (c.getAttribute('title') || c.textContent || '').trim();
        });
        o.pencil = !!r.querySelector('button[aria-label="Update Result After Rework"]');
        rows.push(o);
    });
    return {found: true, rows: rows};
}"""

JS_TRACE_STATE = """() => {
    const shown = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
    const g = document.querySelector('[role="grid"]');
    const dlg = [...document.querySelectorAll('[role="dialog"], [role="alertdialog"], .swal2-popup')].some(shown);
    const stats = {};
    document.querySelectorAll('h4').forEach(h => {
        const cap = h.parentElement && h.parentElement.querySelector('.MuiTypography-caption');
        if (cap) stats[cap.textContent.trim()] = h.textContent.replace(/\\s+/g, ' ').trim();
    });
    const proc = stats['Processed'] || '';
    const pick = re => { const m = proc.match(re); return m ? parseInt(m[1]) : 0; };
    const trk = (stats['Tracking Control'] || '').match(/(\\d+)/);
    const sn = document.querySelector('input[placeholder="Scan serial number..."]');
    return {
        rows: g ? parseInt(g.getAttribute('aria-rowcount') || '0') : -1,
        dialog: dlg,
        ok: pick(/O:\\s*(\\d+)/i),
        ng: pick(/X:\\s*(\\d+)/i),
        tracking: trk ? parseInt(trk[1]) : -1,
        qty: stats['Total Quantity'] || '',
        snEnabled: sn ? !sn.disabled : false
    };
}"""

JS_SN_MODE = """() => {
    const inp = document.querySelector('input[placeholder="Scan serial number..."]');
    if (!inp) return {found: false, mode: null, label: ''};
    const box = inp.closest('.MuiGrid-container');
    const sw = box && box.querySelector('.MuiSwitch-root');
    const label = sw && sw.parentElement
        ? sw.parentElement.textContent.replace(/\\s+/g, ' ').trim() : '';
    let mode = null;
    if (/manual/i.test(label)) mode = 'manual';
    else if (/auto/i.test(label)) mode = 'auto';
    return {found: !!sw, mode: mode, label: label, disabled: !!inp.disabled};
}"""

# --------------------------------------------------------------------
# ประเภทผลลัพธ์และ Helper Functions
# --------------------------------------------------------------------

KIND_NAME = {
    "OK": "ผ่าน",
    "WARN": "ผ่าน (มีข้อความเตือน)",
    "OTHER": "อยู่ Tracking อื่น",
    "LIMIT": "เกินจำนวนครั้งที่กำหนด",
    "TIMEOUT": "ไม่มีผลลัพธ์",
    "NG": "ไม่ผ่าน",
    "SKIP": "ข้าม (รูปแบบไม่ถูก)",
    "ABORT": "ถูกสั่งหยุด",
}

KIND_ICON = {
    "OK": "✓",
    "WARN": "!",
    "OTHER": "✗",
    "LIMIT": "✗",
    "TIMEOUT": "⏱",
    "NG": "✗",
    "SKIP": "–",
    "ABORT": "■",
}

VERIFY_OK = "ถูกต้อง"
VERIFY_ICON = {
    "ถูกต้อง": "✓",
    "Tracking ไม่ตรง": "✗",
    "ไม่เจอในระบบ": "⚠",
    "ยังไม่มี process นี้": "⚠",
    "ผลไม่ผ่าน": "✗",
    "ค้นไม่ได้": "⚠",
}


class TrackingClosed(RuntimeError):
    """Tracking ในเว็บปิดไปเอง — ต้องเปิดใหม่ก่อนยิง serial ต่อ"""


class AutoStopFlags:
    """ตัวควบคุมการหยุดงานแบบ 2 ระดับ (หยุดหลังจบตัวปัจจุบัน vs หยุดฉุกเฉินทันที)"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.stop_requested = False
        self.emergency = False

    def reset(self) -> None:
        with self._lock:
            self.stop_requested = False
            self.emergency = False

    def request_stop(self) -> None:
        with self._lock:
            self.stop_requested = True

    def request_emergency(self) -> None:
        with self._lock:
            self.stop_requested = True
            self.emergency = True

    def should_abort_now(self) -> bool:
        with self._lock:
            return self.emergency or self.stop_requested


def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _rowval(row: dict, key: str) -> str:
    return _clean(str(row.get(key) or ""))


def split_tracking(code: str) -> tuple[str, str]:
    """'2601010001-0013' -> ('2601010001', '0013')  (เลขหน้า = Tracking, เลขหลัง = Lot)"""
    s = str(code or "").strip()
    if "-" not in s:
        raise RuntimeError(f"Tracking '{s}' ต้องมีขีด เช่น 2601010001-0013")
    prefix, _, lot = s.partition("-")
    prefix, lot = prefix.strip(), lot.strip()
    if not prefix or not lot:
        raise RuntimeError(f"Tracking '{s}' ไม่ถูกต้อง")
    return prefix, lot


def parse_prod_lines(lines: list[str], default_tracking: str = "") -> list[dict[str, Any]]:
    """แยกบรรทัดข้อความ -> [{'tracking': ..., 'serials': [...]}]
    บรรทัดที่เป็น Tracking (เช่น 2601010001-0013) = ขึ้น Tracking ใหม่
    """
    groups: list[dict[str, Any]] = []
    current_trk = default_tracking.strip()
    current_sns: list[str] = []

    def flush() -> None:
        nonlocal current_sns
        if current_sns:
            groups.append({"tracking": current_trk, "serials": current_sns})
            current_sns = []

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if RE_TRACKING.match(line):
            flush()
            current_trk = line
        else:
            current_sns.append(line)
    flush()
    return groups


def parse_prod_file(path: str | Path, default_tracking: str = "") -> list[dict[str, Any]]:
    """อ่านไฟล์ .txt สำหรับโหมด Production Trace Record"""
    raw = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    return parse_prod_lines(raw.splitlines(), default_tracking=default_tracking)


def read_serial_files(paths: list[str | Path], serial_length: int = SERIAL_LENGTH) -> tuple[list[str], list[str]]:
    """อ่านไฟล์ .txt หลายไฟล์ -> (serials, warnings); ตัดบรรทัด Tracking และตัวซ้ำออก"""
    serials: list[str] = []
    seen: set[str] = set()
    warnings: list[str] = []

    for p in paths:
        path = Path(p)
        name = path.name
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except Exception as exc:
            warnings.append(f"อ่าน {name} ไม่ได้: {exc}")
            continue
        added = 0
        for raw in text.splitlines():
            line = raw.strip()
            if not line or RE_TRACKING.match(line):
                continue
            if serial_length and len(line) != serial_length:
                warnings.append(f"{name}: '{line}' ไม่ใช่ {serial_length} หลัก — ข้าม")
                continue
            if line in seen:
                warnings.append(f"{name}: {line} ซ้ำ — ข้าม")
                continue
            seen.add(line)
            serials.append(line)
            added += 1
        if added == 0:
            warnings.append(f"{name}: ไม่มี serial ที่ใช้ได้")
    return serials, warnings


def classify_result(status: str, msg: str) -> tuple[str, str]:
    """แปลงข้อความจากเว็บ Trace Record เป็น (kind, reason สั้นๆ)"""
    cleaned = _clean(msg)
    m_other = RE_OTHER_TRACKING.search(cleaned)
    if m_other:
        return "OTHER", f"Tracking อื่น: {m_other.group(1)}"
    m_limit = RE_LIMIT.search(cleaned)
    if m_limit:
        return "LIMIT", f"เกินจำนวนครั้ง: {m_limit.group(1).strip()}"
    if RE_NO_SPEC.search(cleaned):
        return "WARN", "ไม่มี SN Specification"
    if status == "TIMEOUT":
        return "TIMEOUT", "ไม่มีผลลัพธ์"
    if status == "OK":
        return "OK", cleaned or "Pass"
    return "NG", cleaned or "ไม่ผ่าน"


def group_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """รวมคิวงานที่มี Tracking เดียวกันเป็นก้อนเดียว จะได้กด NEW ครั้งเดียวแล้วรันยาว"""
    grouped: list[dict[str, Any]] = []
    by_trk: dict[str, dict[str, Any]] = {}
    for job in jobs:
        trk = str(job.get("tracking") or "").strip()
        if trk not in by_trk:
            entry = {"tracking": trk, "sets": []}
            by_trk[trk] = entry
            grouped.append(entry)
        by_trk[trk]["sets"].append(job)
    return grouped


def check_one(rows: list[dict], tracking: str, judge: str) -> tuple[str, str, list[dict]]:
    """ตรวจซ้ำผลใน TRACE INQUIRY ของ 1 serial -> (verdict, detail, แถวที่ตรง Tracking)"""
    if not rows:
        return "ไม่เจอในระบบ", "ค้นแล้วไม่มีข้อมูล", []
    want_trk = str(tracking or "").split("-", 1)[0].strip()
    matched = [r for r in rows if _rowval(r, "tracking") == want_trk]
    if not matched:
        actual = sorted({_rowval(r, "tracking") for r in rows if _rowval(r, "tracking")})
        return "Tracking ไม่ตรง", f"อยู่ที่ {', '.join(actual) or '-'}", []
    if judge and judge != PROC_FROM_WEB:
        want_proc = judge.strip().upper()
        proc_rows = [r for r in matched if _rowval(r, "process").upper() == want_proc]
        if not proc_rows:
            actual_p = sorted({_rowval(r, "process") for r in matched if _rowval(r, "process")})
            return "ยังไม่มี process นี้", f"มีแต่ {', '.join(actual_p) or '-'}", matched
        if not any(_rowval(r, "resultDesc").lower() == "pass" for r in proc_rows):
            res_list = sorted({_rowval(r, "resultDesc") for r in proc_rows if _rowval(r, "resultDesc")})
            return "ผลไม่ผ่าน", ", ".join(res_list) or "Fail", proc_rows
        return VERIFY_OK, "Pass", proc_rows
    return VERIFY_OK, "พบใน Tracking", matched


# --------------------------------------------------------------------
# ไฟล์ผลลัพธ์ (CSV / TXT / Excel ตรวจซ้ำ) ลงใน <out_folder>/log/
# --------------------------------------------------------------------


def out_path(log_dir: str | Path, name: str) -> Path:
    root = Path(log_dir)
    root.mkdir(parents=True, exist_ok=True)
    return root / name


def save_cancel_results(log_dir: str | Path, results: list[tuple[str, str, str, str, str]]) -> dict[str, str]:
    """เซฟ cancel_result_*.csv และ not_cancelled_*.txt"""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    files: dict[str, str] = {}
    csv_file = out_path(log_dir, f"cancel_result_{ts}.csv")
    with csv_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["time", "serial", "process", "status", "message"])
        w.writerows(results)
    files["csv"] = str(csv_file)

    not_ok = [r[1] for r in results if r[3] != "OK"]
    if not_ok:
        txt_file = out_path(log_dir, f"not_cancelled_{ts}.txt")
        txt_file.write_text("\n".join(not_ok) + "\n", encoding="utf-8")
        files["not_ok"] = str(txt_file)
    return files


def save_prod_results(log_dir: str | Path, results: list[dict[str, Any]]) -> dict[str, str]:
    """เซฟ trace_result_*.csv และ trace_not_ok_*.txt"""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    files: dict[str, str] = {}
    csv_file = out_path(log_dir, f"trace_result_{ts}.csv")
    with csv_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["time", "tracking", "serial", "รอบ", "ผล", "อาการ", "ข้อความจากเว็บ"])
        for r in results:
            w.writerow([
                r.get("time", ""),
                r.get("tracking", ""),
                r.get("serial", ""),
                r.get("round", 1),
                r.get("kind", ""),
                r.get("reason", ""),
                r.get("message", ""),
            ])
    files["csv"] = str(csv_file)

    # เก็บผลล่าสุดต่อ (tracking, serial) เพื่อหาตัวที่ไม่ผ่าน
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for r in results:
        latest[(r.get("tracking", ""), r.get("serial", ""))] = r
    not_ok = [r for r in latest.values() if r.get("kind") not in ("OK", "WARN")]
    if not_ok:
        txt_file = out_path(log_dir, f"trace_not_ok_{ts}.txt")
        lines = [f"{r['tracking']}\t{r['serial']}\t{r['kind']}\t{r['reason']}" for r in not_ok]
        txt_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        files["not_ok"] = str(txt_file)
    return files


def save_verify_files(log_dir: str | Path, rows_out: list[dict[str, Any]]) -> dict[str, str]:
    """เซฟ verify_*.csv และ verify_*.xlsx (ชีทสรุป + ชีทละ MODEL แบ่งกลุ่มตาม TRACKING)"""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    files: dict[str, str] = {}
    csv_file = out_path(log_dir, f"verify_{ts}.csv")
    with csv_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow([
            "serial", "tracking ที่ใส่", "ผลตรวจ", "รายละเอียด",
            "model", "tracking จริง", "process", "result", "station", "lot",
        ])
        for item in rows_out:
            api_rows = item.get("rows") or [{}]
            for r in api_rows:
                w.writerow([
                    item.get("serial", ""),
                    item.get("tracking", ""),
                    item.get("verdict", ""),
                    item.get("detail", ""),
                    _rowval(r, "model"),
                    _rowval(r, "tracking"),
                    _rowval(r, "process"),
                    _rowval(r, "resultDesc"),
                    _rowval(r, "stationName"),
                    _rowval(r, "lot"),
                ])
    files["csv"] = str(csv_file)

    xlsx_file = out_path(log_dir, f"verify_{ts}.xlsx")
    wb = Workbook()
    head_fill = PatternFill("solid", fgColor="1F3864")
    head_font = Font(bold=True, color="FFFFFF")
    ok_fill = PatternFill("solid", fgColor="E2EFDA")
    ng_fill = PatternFill("solid", fgColor="FFC7CE")

    ws_sum = wb.active
    ws_sum.title = "สรุป"
    ws_sum.append(["ผลตรวจ", "จำนวน"])
    for c in range(1, 3):
        ws_sum.cell(1, c).fill = head_fill
        ws_sum.cell(1, c).font = head_font
    counts: dict[str, int] = {}
    for item in rows_out:
        v = item.get("verdict", "")
        counts[v] = counts.get(v, 0) + 1
    for v, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        ws_sum.append([v, cnt])
    ws_sum.column_dimensions["A"].width = 24
    ws_sum.column_dimensions["B"].width = 12

    by_model: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    for item in rows_out:
        api_rows = item.get("rows") or [{}]
        for r in api_rows:
            model = _rowval(r, "model") or "ไม่เจอในระบบ"
            by_model.setdefault(model, []).append((item, r))

    used_names = {"สรุป"}
    headers = ("ลำดับ", "TRACKING", "SERIAL", "PROCESS", "RESULT", "STATION", "LOT", "TRACKING ที่ใส่", "ผลตรวจ", "รายละเอียด")
    widths = (7, 16, 22, 16, 10, 18, 12, 18, 18, 30)

    for model, entries in sorted(by_model.items()):
        base = (re.sub(r"[\\/*?:\[\]]", "-", model).strip() or "MODEL")[:31]
        sname, idx = base, 2
        while sname.lower() in {u.lower() for u in used_names}:
            suffix = f"_{idx}"
            sname, idx = base[: 31 - len(suffix)] + suffix, idx + 1
        used_names.add(sname)
        ws = wb.create_sheet(sname)
        ws.append(list(headers))
        for col_i, w in enumerate(widths, start=1):
            ws.column_dimensions[chr(64 + col_i)].width = w
            cell = ws.cell(1, col_i)
            cell.fill = head_fill
            cell.font = head_font
            cell.alignment = Alignment(horizontal="center")
        entries.sort(key=lambda x: _rowval(x[1], "tracking"))
        for i, (item, r) in enumerate(entries, start=1):
            ws.append([
                i,
                _rowval(r, "tracking"),
                item.get("serial", ""),
                _rowval(r, "process"),
                _rowval(r, "resultDesc"),
                _rowval(r, "stationName"),
                _rowval(r, "lot"),
                item.get("tracking", ""),
                item.get("verdict", ""),
                item.get("detail", ""),
            ])
            v_cell = ws.cell(ws.max_row, 9)
            v_cell.fill = ok_fill if item.get("verdict") == VERIFY_OK else ng_fill
            v_cell.alignment = Alignment(horizontal="center")
        ws.freeze_panes = "A2"

    wb.save(xlsx_file)
    files["xlsx"] = str(xlsx_file)
    return files


def save_analysis_csv(log_dir: str | Path, rows_out: list[dict[str, Any]]) -> str:
    """เซฟ analysis_result_*.csv (ตรงคอลัมน์ AutoSIIXTool v40 เป๊ะ)"""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_file = out_path(log_dir, f"analysis_result_{ts}.csv")
    with csv_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["ลำดับ", "Serial", "ผล", "รายละเอียด", "Model", "Tracking", "Process", "Result เดิม"])
        for i, r in enumerate(rows_out, start=1):
            w.writerow([
                i,
                r.get("serial", ""),
                r.get("kind", ""),
                r.get("message", ""),
                r.get("model", ""),
                r.get("tracking", ""),
                r.get("process", ""),
                r.get("result", ""),
            ])
    return str(csv_file)


def save_rework_csv(log_dir: str | Path, rows_out: list[dict[str, Any]]) -> str:
    """เซฟ rework_result_*.csv (ตรงคอลัมน์ AutoSIIXTool v40 เป๊ะ)"""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_file = out_path(log_dir, f"rework_result_{ts}.csv")
    with csv_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["ลำดับ", "Serial", "ผล", "รายละเอียด", "Model", "Tracking", "ค่าที่เลือก", "แถว Rework", "กด Pass ได้"])
        for i, r in enumerate(rows_out, start=1):
            w.writerow([
                i,
                r.get("serial", ""),
                r.get("kind", ""),
                r.get("message", ""),
                r.get("model", ""),
                r.get("tracking", ""),
                r.get("picked", ""),
                r.get("rework_rows", ""),
                r.get("rework_pass", ""),
            ])
    return str(csv_file)


# --------------------------------------------------------------------
# ตัวควบคุม Chrome (Playwright) สำหรับ Auto SIIX ทั้ง 4 งาน
# --------------------------------------------------------------------


class AutoSiixWeb:
    """ควบคุม Chrome/Edge (Playwright) ให้ทำงานครบทั้ง 4 โหมดตรงตาม AutoSIIXTool v40"""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        log: Callable[[str], None] = print,
        log_dir: str | Path | None = None,
        flags: AutoStopFlags | None = None,
        creds: tuple[str, str] | None = None,
        headless: bool = False,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.log = log
        self.log_dir = Path(log_dir) if log_dir else Path("log")
        self.flags = flags or AutoStopFlags()
        self.username, self.password = creds if creds else ("", "")
        self.headless = headless

        self.pw = None
        self.browser = None
        self.page = None
        self.process_options: list[str] = []
        self.trace_process_options: list[str] = []
        self._inq: dict[str, Any] | None = None

    def _url(self, path: str) -> str:
        return urljoin(self.base_url + "/", path.lstrip("/"))

    def alive(self) -> bool:
        try:
            return bool(self.browser and self.browser.is_connected() and self.page and not self.page.is_closed())
        except Exception:
            return False

    def ensure_browser(self) -> None:
        if self.alive():
            return
        if self.browser is not None:
            self.log("⚠ Chrome ถูกปิดไป — เปิดใหม่ให้เอง แล้ว login ให้อัตโนมัติ")
        self.launch()

    def _open_chrome(self) -> None:
        last_err: Exception | None = None
        for channel in BROWSER_CHANNELS:
            try:
                args = [] if self.headless else [f"--window-size={BROWSER_WIDTH},{BROWSER_HEIGHT}", "--window-position=0,0"]
                self.browser = self.pw.chromium.launch(channel=channel, headless=self.headless, args=args)
                self.log(f"✓ เปิด {channel} แล้ว")
                return
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"เปิด Chrome/Edge ไม่ได้ ({last_err})")

    def launch(self) -> None:
        from playwright.sync_api import sync_playwright

        self._close_browser()
        if self.pw is None:
            self.pw = sync_playwright().start()
        try:
            self._open_chrome()
        except Exception as exc:
            self.log(f"⚠ เปิด Chrome ไม่ได้ ({exc}) — เริ่มใหม่ทั้งชุดแล้วลองอีกครั้ง")
            self.close()
            self.pw = sync_playwright().start()
            self._open_chrome()
        ctx = self.browser.new_context(no_viewport=not self.headless)
        self.page = ctx.new_page()
        self.page.set_default_timeout(ACTION_TIMEOUT_MS)

    def _close_browser(self) -> None:
        try:
            if self.browser and self.browser.is_connected():
                self.browser.close()
        except Exception:
            pass
        self.browser = None
        self.page = None
        self._inq = None

    def close(self) -> None:
        self._close_browser()
        if self.pw is not None:
            try:
                self.pw.stop()
            except Exception:
                pass
            self.pw = None

    def __enter__(self) -> AutoSiixWeb:
        self.ensure_browser()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _visible(self, selector: str) -> bool:
        try:
            return self.page.locator(selector).first.is_visible()
        except Exception:
            return False

    def _dismiss_popup(self) -> None:
        try:
            dlg = self.page.locator(SEL_DIALOG).first
            if dlg.count():
                btn = dlg.locator("button:visible").filter(has_text=RE_ACK_BTN).first
                if btn.count():
                    btn.click()
                    time.sleep(0.2)
        except Exception:
            pass

    def _page_error_text(self) -> str:
        try:
            return _clean(
                self.page.evaluate(
                    """() => {
                        const sel = '[role="alert"], .MuiAlert-message, .MuiFormHelperText-root.Mui-error, .swal2-html-container, .swal2-title';
                        return [...document.querySelectorAll(sel)]
                            .filter(e => e.offsetParent !== null)
                            .map(e => e.textContent.trim()).filter(Boolean).join(' | ');
                    }"""
                )
            )
        except Exception:
            return ""

    def _login(self) -> None:
        self._dismiss_popup()
        user_box = self.page.locator(SEL_USER_INPUT).first
        pwd_box = self.page.locator(SEL_PASSWORD).first
        if not self.username or not self.password or not user_box.count() or not pwd_box.count():
            self._wait_manual_login()
            return
        self.log("  เจอหน้า login — กรอกแล้วกด login ให้อัตโนมัติ")
        user_box.fill(self.username)
        pwd_box.fill(self.password)

        def by_text():
            btn = self.page.locator('button:visible, input[type="submit"]:visible, [role="button"]:visible').filter(has_text=RE_LOGIN_BTN).first
            if btn.count():
                btn.click()
                return True
            return False

        def by_submit():
            btn = self.page.locator('button[type="submit"]:visible, input[type="submit"]:visible').first
            if btn.count():
                btn.click()
                return True
            return False

        def by_enter():
            pwd_box.press("Enter")
            return True

        def by_form_button():
            btn = pwd_box.locator("xpath=ancestor::form[1]//button | ancestor::div[.//button][1]//button").filter(visible=True).first
            if btn.count():
                btn.click()
                return True
            return False

        for label, fn in (("ปุ่ม Login", by_text), ("ปุ่ม submit", by_submit), ("Enter", by_enter), ("ปุ่มในกล่อง login", by_form_button)):
            try:
                if fn():
                    self.log(f"  กด login ด้วย: {label}")
                    break
            except Exception:
                continue

        deadline = time.time() + LOGIN_TIMEOUT
        while time.time() < deadline:
            if not self._visible(SEL_PASSWORD):
                self.log("✓ login เว็บสำเร็จ")
                return
            err = self._page_error_text()
            if err:
                raise RuntimeError(f"login ไม่สำเร็จ: {err}")
            time.sleep(0.25)
        err = self._page_error_text()
        raise RuntimeError(f"login ไม่สำเร็จ{': ' + err if err else ' — username/password ผิด?'}")

    def _wait_manual_login(self) -> None:
        self.log(f"  ⚠ กรอก login ให้อัตโนมัติไม่ได้ — ให้ login เองในหน้าต่าง Chrome ภายใน {int(MANUAL_LOGIN_TIMEOUT)} วิ")
        deadline = time.time() + MANUAL_LOGIN_TIMEOUT
        while time.time() < deadline:
            if not self._visible(SEL_PASSWORD):
                self.log("✓ login เว็บสำเร็จ")
                return
            time.sleep(0.5)
        raise RuntimeError("หมดเวลารอ login ใน Chrome")

    def dump_debug(self, reason: str) -> str | None:
        """เซฟ HTML ของ popup หรือทั้งหน้าลง log/debug_*.html เพื่อใช้วิเคราะห์ปัญหา"""
        try:
            html = self.page.evaluate(
                """() => {
                    const d = [...document.querySelectorAll('[role="dialog"], [role="alertdialog"], .swal2-popup')]
                        .filter(e => e.getClientRects().length > 0);
                    return d.length ? d.map(e => e.outerHTML).join('<hr>') : document.documentElement.outerHTML;
                }"""
            )
            dest = out_path(self.log_dir, f"debug_{datetime.now():%Y%m%d_%H%M%S}.html")
            dest.write_text(f"<!-- {reason} -->\n{html}", encoding="utf-8")
            self.log(f"  💾 เซฟหน้าเว็บไว้ตรวจ: {dest}")
            return str(dest)
        except Exception as exc:
            self.log(f"  ⚠ เซฟ debug ไม่สำเร็จ: {exc}")
            return None

    # ================================================================
    # 1) Engineer — Cancel SN (/traceability/snCancel)
    # ================================================================

    def _wait_serial_or_login(self, timeout: float = PAGE_LOAD_TIMEOUT) -> str | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._visible(SEL_SERIAL_INPUT):
                return "serial"
            if self._visible(SEL_PASSWORD):
                return "login"
            time.sleep(0.2)
        return None

    def open_sn_cancel(self) -> None:
        self.ensure_browser()
        target = self._url(SN_CANCEL_PATH)
        if SN_CANCEL_PATH.lower() not in (self.page.url or "").lower():
            self.log(f"  ไปหน้า {target}")
            self.page.goto(target)
        found = self._wait_serial_or_login(PAGE_LOAD_TIMEOUT)
        if found == "login":
            self._login()
            if SN_CANCEL_PATH.lower() not in (self.page.url or "").lower():
                self.page.goto(target)
            found = self._wait_serial_or_login(PAGE_LOAD_TIMEOUT)
            if found != "serial":
                raise RuntimeError("login แล้วแต่เข้าหน้า snCancel ไม่ได้ — user นี้อาจไม่มีสิทธิ์")
        elif found != "serial":
            raise RuntimeError("หน้าเว็บโหลดไม่ขึ้น (ไม่เจอช่อง Serial และไม่เจอหน้า login)")
        self.log(f"✓ อยู่หน้า {SN_CANCEL_PATH}")

    def session_info(self) -> dict[str, str]:
        return self.page.evaluate(
            """() => {
                const out = {};
                for (const lab of ['Station', 'IP', 'Employee', 'Cancelled this session', 'Status']) {
                    const p = [...document.querySelectorAll('p')].find(e => e.textContent.trim() === lab);
                    if (p && p.parentElement) out[lab] = p.parentElement.textContent.trim().slice(lab.length).trim();
                }
                return out;
            }"""
        )

    def current_process(self) -> str:
        return _clean(self.page.locator(XPATH_PROCESS_COMBO).first.inner_text())

    def read_process_options(self) -> list[str]:
        self.page.locator(XPATH_PROCESS_COMBO).first.click()
        self.page.locator(SEL_OPTION).first.wait_for(state="visible", timeout=5000)
        opts = [_clean(t) for t in self.page.locator(SEL_OPTION).all_inner_texts() if _clean(t)]
        self.page.keyboard.press("Escape")
        try:
            self.page.locator('ul[role="listbox"]').first.wait_for(state="hidden", timeout=2000)
        except Exception:
            pass
        self.process_options = opts
        return opts

    def select_process(self, name: str) -> None:
        if self.current_process() == name:
            return
        self.page.locator(XPATH_PROCESS_COMBO).first.click()
        opt = self.page.locator(SEL_OPTION).filter(has_text=re.compile(rf"^\s*{re.escape(name)}\s*$")).first
        opt.click()
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if self.current_process() == name:
                self.log(f"  Process -> {name}")
                return
            time.sleep(POLL)
        raise RuntimeError(f"เลือก Process '{name}' ไม่สำเร็จ (ตอนนี้เป็น '{self.current_process()}')")

    def set_cancel_mode(self, mode: str) -> None:
        btn = self.page.locator(SEL_MODE_BTN.format(mode)).first
        if btn.get_attribute("aria-pressed") == "true":
            return
        btn.click()
        deadline = time.time() + 4.0
        while time.time() < deadline:
            if btn.get_attribute("aria-pressed") == "true":
                return
            time.sleep(POLL)
        raise RuntimeError(f"ตั้ง Cancel Mode = {mode} ไม่สำเร็จ")

    def cancel_mode(self) -> str:
        for m in ("single", "cascade"):
            if self.page.locator(SEL_MODE_BTN.format(m)).first.get_attribute("aria-pressed") == "true":
                return m
        return "?"

    def grid_rowcount(self) -> int:
        return int(
            self.page.evaluate(
                """() => {
                    const g = document.querySelector('[role="grid"]');
                    return g ? parseInt(g.getAttribute('aria-rowcount') || '0') : -1;
                }"""
            )
        )

    def page_state(self) -> dict[str, Any]:
        return self.page.evaluate(
            """() => {
                const g = document.querySelector('[role="grid"]');
                const shown = e => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
                const dlg = [...document.querySelectorAll('[role="dialog"], [role="alertdialog"], .swal2-popup')].some(shown);
                return {rows: g ? parseInt(g.getAttribute('aria-rowcount') || '0') : -1, dialog: dlg};
            }"""
        )

    def _grid_rows(self, edge: str | None = None) -> list[dict[str, Any]]:
        if edge in ("bottom", "top"):
            self.page.evaluate(
                """(edge) => {
                    const g = document.querySelector('[role="grid"]');
                    const sc = g && g.querySelector('.MuiDataGrid-virtualScroller');
                    if (sc) sc.scrollTop = edge === 'bottom' ? sc.scrollHeight : 0;
                }""",
                edge,
            )
            time.sleep(0.15)
        return self.page.evaluate(
            """() => {
                const g = document.querySelector('[role="grid"]');
                if (!g) return [];
                const heads = {};
                g.querySelectorAll('[role="columnheader"]').forEach(h => {
                    heads[h.getAttribute('aria-colindex')] = h.textContent.trim().toLowerCase();
                });
                const rows = [];
                g.querySelectorAll('[role="row"][aria-rowindex]').forEach(r => {
                    if (r.querySelector('[role="columnheader"]')) return;
                    const o = {rowindex: parseInt(r.getAttribute('aria-rowindex'))};
                    r.querySelectorAll('[role="gridcell"]').forEach(c => {
                        const k = heads[c.getAttribute('aria-colindex')];
                        if (k) o[k] = (c.getAttribute('title') || c.textContent || '').trim();
                    });
                    rows.push(o);
                });
                return rows;
            }"""
        )

    def find_result_row(self, serial: str, rowcount: int) -> dict[str, Any] | None:
        for edge in (None, "bottom", "top"):
            for r in reversed(self._grid_rows(edge)):
                if serial in str(r.get("serial") or ""):
                    return r
        return None

    def handle_dialog(self) -> tuple[str, str, list[str]] | None:
        dlg = self.page.locator(SEL_DIALOG).first
        if not dlg.count():
            return None
        try:
            text = _clean(dlg.inner_text())
            btns = dlg.locator("button:visible")
            labels = [_clean(t) for t in btns.all_inner_texts()]
        except Exception:
            return None

        def click(idx: int, kind: str) -> tuple[str, str, list[str]]:
            self.log(f"  [popup] '{text}'  ปุ่ม {labels}")
            self.log(f"  -> กด '{labels[idx]}'")
            btns.nth(idx).click()
            try:
                dlg.wait_for(state="hidden", timeout=4000)
            except Exception:
                pass
            return (kind, text, labels)

        if not labels:
            if RE_SUCCESS.search(text) or RE_ALREADY.search(text):
                return ("info", text, labels)
            return ("unknown", text, labels)

        if RE_ALREADY.search(text):
            for i, lb in enumerate(labels):
                if RE_ACK_BTN.match(lb):
                    return click(i, "ack")
            return ("unknown", text, labels)

        for i, lb in enumerate(labels):
            if RE_CONFIRM_BTN.match(lb):
                return click(i, "confirmed")
        if len(labels) == 1 and RE_ACK_BTN.match(labels[0]):
            return click(0, "ack")
        return ("unknown", text, labels)

    def _close_info_popup(self) -> None:
        try:
            dlg = self.page.locator(SEL_DIALOG).first
            if dlg.count() and not dlg.locator("button:visible").count():
                try:
                    dlg.wait_for(state="hidden", timeout=2500)
                except Exception:
                    self.page.keyboard.press("Escape")
        except Exception:
            pass

    def _wait_result(self, serial: str, before: int, deadline: float) -> str | None:
        ack_msg: str | None = None
        while time.time() < deadline:
            if self.flags.should_abort_now():
                return None
            st = self.page_state()
            if st.get("dialog"):
                res = self.handle_dialog()
                if res:
                    kind, text, labels = res
                    if kind == "unknown":
                        self.log(f"  [popup ไม่รู้จัก] '{text}'  ปุ่ม {labels}")
                        self.dump_debug(f"unknown popup: {text} / {labels}")
                        raise RuntimeError(f"เจอ popup ที่ไม่รู้จัก: '{text}' ปุ่ม {labels} — หยุดให้ตรวจเอง")
                    if kind == "info":
                        self.log(f"  [popup] '{text}'  (ไม่มีปุ่ม -> ไปต่อ)")
                        self._close_info_popup()
                        return text
                    if kind == "ack":
                        ack_msg = text
                        deadline = min(deadline, time.time() + ACK_GRACE)
            if st.get("rows", -1) > before:
                row = self.find_result_row(serial, st["rows"])
                if row:
                    return _clean(row.get("message") or "(ไม่มีข้อความ)")
                self.dump_debug(f"new row but serial {serial} not found")
                return "(มีแถวใหม่ แต่หา serial ไม่เจอในตาราง)"
            time.sleep(POLL)
        if ack_msg is not None:
            return ack_msg
        self.dump_debug(f"timeout serial {serial}")
        return "TIMEOUT (ไม่มีผลลัพธ์)"

    def submit_serial(self, serial: str) -> str | None:
        before = self.grid_rowcount()
        box = self.page.locator(SEL_SERIAL_INPUT).first
        box.fill("")
        box.fill(serial)
        if _clean(box.input_value()) != serial:
            raise RuntimeError(f"ใส่ serial ไม่ตรง (ในช่อง = '{box.input_value()}')")
        btn = box.locator("xpath=ancestor::div[contains(@class,'MuiGrid-container')][1]//button").first
        lbl = _clean(btn.inner_text()).lower()
        if "cancel" not in lbl:
            raise RuntimeError(f"ปุ่มข้างช่อง Serial ไม่ใช่ Cancel ('{lbl}') — หยุดเพื่อความปลอดภัย")
        btn.click()
        msg = self._wait_result(serial, before, time.time() + RESULT_TIMEOUT)
        if self.page_state().get("dialog"):
            self._close_info_popup()
        return msg

    # ================================================================
    # 2) Trace Inquiry — ตรวจซ้ำอัตโนมัติหลัง Production Trace Record
    # ================================================================

    def open_trace_inquiry(self):
        target = self._url(TRACE_INQUIRY_PATH)
        base_path = TRACE_INQUIRY_PATH.split("#", 1)[0].lower()
        if base_path not in (self.page.url or "").lower():
            self.page.goto(target)
        tab = self.page.get_by_role("tab", name=RE_INQUIRY_TAB).or_(
            self.page.get_by_text(re.compile(r"^\s*trace\s*inquiry\s*$", re.I))
        ).locator("visible=true").first
        tab.wait_for(timeout=15_000)
        tab.click()
        box = self.page.get_by_label(RE_SERIAL_LABEL).locator("visible=true").first
        box.wait_for(timeout=15_000)
        return box

    def _inquiry_dates(self) -> tuple[str, str]:
        now = time.time()
        start = time.strftime("%Y-%m-%d 00:00:00", time.localtime(now - VERIFY_DAYS_BACK * 86400))
        end = time.strftime("%Y-%m-%d 23:59:59", time.localtime(now))
        return start, end

    def _inquiry_by_page(self, serial: str) -> list[dict[str, Any]]:
        box = self.open_trace_inquiry()
        search_btn = self.page.get_by_role("button", name="Search", exact=True).locator("visible=true").first
        with self.page.expect_response(
            lambda r: API_INQUIRY in r.url and r.status != 401,
            timeout=VERIFY_TIMEOUT_MS,
        ) as info:
            box.fill(serial)
            search_btn.click()
        resp = info.value
        req = resp.request
        try:
            hdrs = {
                k: v for k, v in req.all_headers().items()
                if k.lower() in ("authorization", "content-type", "accept")
            }
            self._inq = {"url": req.url, "body": req.post_data or "{}", "headers": hdrs}
        except Exception:
            pass
        if not resp.ok:
            raise RuntimeError(f"เว็บตอบกลับ {resp.status} ตอนค้น serial")
        return resp.json()

    def trace_inquiry(self, serial: str) -> list[dict[str, Any]]:
        if self._inq is None:
            return self._inquiry_by_page(serial)
        start, end = self._inquiry_dates()
        res = self.page.evaluate(
            JS_INQUIRY,
            dict(self._inq, serial=serial, start=start, end=end),
        )
        if isinstance(res, dict) and "rows" in res:
            return res["rows"]
        self._inq = None
        return self._inquiry_by_page(serial)

    # ================================================================
    # 3) Trace Analysis (Engineer: ดินสอ -> Update) & (Production: Rework 13 ขั้น)
    # ================================================================

    def _ana_serial_box(self):
        return self.page.get_by_label(RE_ANA_SERIAL_LABEL).locator("visible=true").first

    def _wait_ana_or_login(self, timeout: float = PAGE_LOAD_TIMEOUT) -> str | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self._ana_serial_box().is_visible():
                    return "ana"
            except Exception:
                pass
            if self._visible(SEL_PASSWORD):
                return "login"
            time.sleep(0.2)
        return None

    def open_trace_analysis(self) -> None:
        self.ensure_browser()
        target = self._url(ANALYSIS_PATH)
        if ANALYSIS_PATH.lower() not in (self.page.url or "").lower():
            self.log(f"  ไปหน้า {target}")
            self.page.goto(target)
        found = self._wait_ana_or_login(PAGE_LOAD_TIMEOUT)
        if found == "login":
            self._login()
            if ANALYSIS_PATH.lower() not in (self.page.url or "").lower():
                self.page.goto(target)
            found = self._wait_ana_or_login(PAGE_LOAD_TIMEOUT)
        if found != "ana":
            raise RuntimeError("หน้า Trace Analysis โหลดไม่ขึ้น (ไม่เจอช่อง Serial)")
        self._ana_widen_dates()
        self.log(f"✓ อยู่หน้า {ANALYSIS_PATH}")

    def _ana_widen_dates(self) -> None:
        start = time.strftime("%Y-%m-%d", time.localtime(time.time() - ANA_DAYS_BACK * 86400))
        try:
            box = self.page.get_by_label("Start Date").locator("visible=true").first
            box.fill(start)
            self.log(f"  ตั้ง Start Date = {start}  (ย้อนหลัง {ANA_DAYS_BACK} วัน)")
        except Exception as exc:
            self.log(f"  ⚠ ตั้งวันที่ย้อนหลังไม่ได้ ใช้ช่วงเดิมของเว็บ ({exc})")

    @staticmethod
    def _ana_sig(state: dict[str, Any]) -> tuple[int, tuple[str, ...]]:
        rows = state.get("rows") or []
        return int(state.get("count", -1)), tuple(str(r.get("serial") or "") for r in rows[:5])

    def _ana_search(self, serial: str) -> list[dict[str, Any]]:
        self._ana_serial_box().fill(serial)
        before_sig = self._ana_sig(self.page.evaluate(JS_ANA_STATE))
        btn = self.page.locator(SEL_ANA_SEARCH).locator("visible=true").first
        try:
            with self.page.expect_response(
                lambda r: r.request.method == "POST" and "/api/" in r.url and r.status != 401,
                timeout=int(ANA_SEARCH_TIMEOUT * 1000),
            ):
                btn.click()
        except Exception:
            pass
        deadline = time.time() + ANA_SEARCH_TIMEOUT
        settle_until = time.time() + ANA_SETTLE
        while time.time() < deadline:
            st = self.page.evaluate(JS_ANA_STATE)
            if not st.get("busy"):
                rows = [r for r in (st.get("rows") or []) if serial in str(r.get("serial") or "")]
                if rows:
                    return rows
                if self._ana_sig(st) != before_sig and time.time() >= settle_until:
                    return []
                if time.time() >= settle_until:
                    return []
            time.sleep(0.15)
        return []

    def _ana_click_dialog(self, dlg, pattern: re.Pattern) -> bool:
        try:
            btn = dlg.get_by_role("button", name=pattern).locator("visible=true").first
            if btn.count():
                btn.click(timeout=RW_CLICK_TIMEOUT)
                return True
        except Exception:
            pass
        return False

    def _ana_dialog(self):
        return self.page.locator(SEL_DIALOG).first

    def _ana_wait_dialog(self, pattern: re.Pattern | None = None, timeout: float = ANA_DIALOG_TIMEOUT) -> tuple[Any, str] | tuple[None, str]:
        dlg = self._ana_dialog()
        try:
            dlg.wait_for(state="visible", timeout=int(timeout * 1000))
            txt = _clean(dlg.inner_text())
            if pattern and not pattern.search(txt):
                return None, txt
            return dlg, txt
        except Exception:
            return None, ""

    def _ana_wait_dialog_done(self, own: re.Pattern = RE_ANA_DIALOG_TITLE) -> tuple[bool, str]:
        deadline = time.time() + ANA_DIALOG_TIMEOUT
        note = ""
        while time.time() < deadline:
            dlg = self._ana_dialog()
            if not dlg.count():
                return True, note
            try:
                txt = _clean(dlg.inner_text())
            except Exception:
                return True, note
            if not own.search(txt):
                note = txt
                if self._ana_click_dialog(dlg, RE_ACK_BTN):
                    time.sleep(0.2)
                    continue
                return True, note
            time.sleep(0.15)
        return False, note

    def analysis_one(self, serial: str) -> dict[str, Any]:
        """Engineer Trace Analysis: ค้น -> กดดินสอ -> ตรวจ serial ใน popup -> กด Update"""
        rows = self._ana_search(serial)
        if not rows:
            return {"kind": "NOT_FOUND", "message": "ค้นไม่เจอ serial นี้ในหน้า Analysis"}
        first = rows[0]
        meta = {
            "model": first.get("model", ""),
            "tracking": first.get("tracking", ""),
            "process": first.get("process", ""),
            "result": first.get("result", ""),
            "rows": len(rows),
        }
        if not first.get("pencil"):
            return {**meta, "kind": "NO_PENCIL", "message": "แถวนี้ไม่มีดินสอ (แก้ไขไม่ได้) — ข้าม"}

        row_loc = self.page.locator('[role="grid"]').first.locator(f'[role="row"][aria-rowindex="{first["rowindex"]}"]').first
        row_loc.locator(SEL_ANA_PENCIL).first.click()
        dlg = self._ana_dialog()
        try:
            dlg.wait_for(state="visible", timeout=int(ANA_DIALOG_TIMEOUT * 1000))
        except Exception:
            self.dump_debug(f"analysis: no dialog for {serial}")
            return {**meta, "kind": "NG", "message": "กดดินสอแล้ว popup ไม่ขึ้น"}

        txt = _clean(dlg.inner_text())
        if serial not in txt.replace(" ", ""):
            self.dump_debug(f"analysis: popup serial mismatch {serial}")
            self._ana_click_dialog(dlg, RE_ANA_CANCEL_BTN)
            return {**meta, "kind": "NG", "message": f"popup ไม่ใช่ serial นี้ — ปิดทิ้งแล้ว ({txt[:80]})"}

        if not self._ana_click_dialog(dlg, RE_ANA_UPDATE_BTN):
            self.dump_debug(f"analysis: no update button {serial}")
            self._ana_click_dialog(dlg, RE_ANA_CANCEL_BTN)
            return {**meta, "kind": "NG", "message": "หาปุ่ม Update ใน popup ไม่เจอ"}

        closed, note = self._ana_wait_dialog_done(RE_ANA_DIALOG_TITLE)
        if not closed:
            self.dump_debug(f"analysis: dialog stuck after update {serial}")
            self._ana_click_dialog(dlg, RE_ANA_CANCEL_BTN)
            return {**meta, "kind": "NG", "message": "กด Update แล้ว popup ไม่ปิด"}
        return {**meta, "kind": "OK", "message": f"กด Update แล้ว{' — ' + note if note else ''}"}

    # ---- Production Rework (13 ขั้น) ---------------------------------

    def _rw_close_popper(self) -> None:
        try:
            if self.page.locator('ul[role="listbox"]').count():
                self.page.keyboard.press("Escape")
                time.sleep(0.15)
        except Exception:
            pass

    def _rw_field(self, dlg, label: str):
        for loc in (
            dlg.get_by_label(label, exact=True).locator("visible=true").first,
            dlg.get_by_label(label).locator("visible=true").first,
            dlg.locator(f'[aria-label*="{label}"]').locator("visible=true").first,
        ):
            try:
                if loc.count():
                    return loc
            except Exception:
                continue
        raise RuntimeError(f"หาช่อง {label} ใน popup ไม่เจอ")

    def _rw_pick(self, dlg, label: str, value: str) -> str:
        self._rw_close_popper()
        field = self._rw_field(dlg, label)
        field.click(timeout=RW_CLICK_TIMEOUT)
        typed = False
        try:
            field.fill("", timeout=RW_FILL_TIMEOUT)
            field.type(value, delay=20)
            typed = True
        except Exception:
            pass

        opts = self.page.locator(SEL_OPTION)
        try:
            opts.first.wait_for(state="visible", timeout=RW_OPTION_TIMEOUT)
        except Exception:
            raise RuntimeError(
                f"ช่อง {label}: กดแล้วไม่มีรายการตัวเลือกขึ้นมา" + (f" (พิมพ์ '{value}' ไปแล้ว)" if typed else "")
            ) from None

        want = value.strip().lower()
        count = opts.count()
        texts = [_clean(opts.nth(i).inner_text()) for i in range(min(count, 200))]
        idx = next((i for i, t in enumerate(texts) if t.lower() == want), None)
        if idx is None:
            idx = next((i for i, t in enumerate(texts) if want in t.lower()), None)
        if idx is None:
            sample = ", ".join(texts[:5])
            raise RuntimeError(f"{label}: ในเว็บไม่มีตัวเลือก '{value}' (มี {len(texts)} ตัว เช่น {sample})")
        chosen = texts[idx]
        opts.nth(idx).click(timeout=RW_CLICK_TIMEOUT)
        self._rw_close_popper()
        return chosen

    def analyze_fail(self, serial: str, error_msg: str) -> str:
        """ขั้น 1-4: กด ANALYZE FAIL BEFORE PROCESS -> ใส่ S/N + ข้อความ -> กด Analyze Fail"""
        self.page.locator(SEL_AF_BTN).locator("visible=true").first.click()
        dlg, _ = self._ana_wait_dialog(RE_AF_DIALOG)
        if dlg is None:
            raise RuntimeError("กด Analyze Fail Before Process แล้ว popup ไม่ขึ้น")
        dlg.locator(SEL_AF_SN).first.fill(serial)
        dlg.locator(SEL_AF_MSG).first.fill(error_msg)
        btn = dlg.get_by_role("button", name=RE_AF_GO).locator("visible=true").first
        if not btn.count():
            self._ana_click_dialog(dlg, RE_ANA_CANCEL_BTN)
            raise RuntimeError("หาปุ่ม Analyze Fail ใน popup ไม่เจอ")
        btn.click()
        closed, note = self._ana_wait_dialog_done(RE_AF_DIALOG)
        if not closed:
            self.dump_debug(f"analyze_fail stuck {serial}")
            self._ana_click_dialog(dlg, RE_ANA_CANCEL_BTN)
            raise RuntimeError("กด Analyze Fail แล้ว popup ไม่ปิด")
        return note

    def create_rework(self, serial: str, cfg: dict[str, Any]) -> dict[str, Any]:
        """ขั้น 5-11: SEARCH -> Create Rework Record -> Position/Defect/Action -> CREATE REWORK"""
        rows = self._ana_search(serial)
        if not rows:
            return {"kind": "NOT_FOUND", "message": "ค้นไม่เจอ serial นี้หลังกด Analyze Fail"}
        first = rows[0]
        meta = {
            "model": first.get("model", ""),
            "tracking": first.get("tracking", ""),
            "process": first.get("process", ""),
            "result": first.get("result", ""),
            "rows": len(rows),
        }
        row_loc = self.page.locator('[role="grid"]').first.locator(f'[role="row"][aria-rowindex="{first["rowindex"]}"]').first
        rw_btn = row_loc.locator(SEL_ANA_REWORK).first
        if not rw_btn.count():
            return {**meta, "kind": "NO_REWORK_BTN", "message": "แถวนี้ไม่มีปุ่ม Create Rework Record (ยังไม่เป็น Fail?)"}
        rw_btn.click()
        dlg, txt = self._ana_wait_dialog(RE_RW_DIALOG)
        if dlg is None:
            self.dump_debug(f"create_rework: wrong dialog {serial}")
            return {**meta, "kind": "NG", "message": f"popup ไม่ใช่ Create Rework Record ({txt[:80]})"}
        if serial not in txt.replace(" ", ""):
            self.dump_debug(f"create_rework: serial mismatch {serial}")
            self._ana_click_dialog(dlg, RE_ANA_CANCEL_BTN)
            return {**meta, "kind": "NG", "message": f"popup ไม่ใช่ serial นี้ — ปิดทิ้งแล้ว ({txt[:80]})"}

        picked: dict[str, str] = {}
        try:
            for field_label, key in zip(ANA_RW_FIELDS, ("position", "defect", "action")):
                val = str(cfg.get(key) or "").strip()
                if field_label == "Position" and not val:
                    self.log("     Position = (ไม่ใส่)")
                    continue
                chosen = self._rw_pick(dlg, field_label, val)
                picked[field_label] = chosen
                self.log(f"     {field_label} = {chosen}")
        except Exception as exc:
            self.dump_debug(f"create_rework: fill failed {serial}: {exc}")
            self._ana_click_dialog(dlg, RE_ANA_CANCEL_BTN)
            return {**meta, "kind": "NG", "message": f"กรอกช่องไม่สำเร็จ — ปิด popup แล้ว ({exc})"}

        picked_str = "  ".join(f"{k}={v}" for k, v in picked.items())
        self._rw_close_popper()
        create_btn = dlg.get_by_role("button", name=RE_RW_CREATE).locator("visible=true").first
        if not create_btn.count():
            self.dump_debug(f"create_rework: no create button {serial}")
            self._ana_click_dialog(dlg, RE_ANA_CANCEL_BTN)
            return {**meta, "kind": "NG", "picked": picked_str, "message": "หาปุ่ม CREATE REWORK ไม่เจอ — ปิด popup แล้ว"}
        if not create_btn.is_enabled(timeout=RW_FILL_TIMEOUT):
            self.dump_debug(f"create_rework: create disabled {serial}")
            self._ana_click_dialog(dlg, RE_ANA_CANCEL_BTN)
            return {
                **meta,
                "kind": "NG",
                "picked": picked_str,
                "message": "ปุ่ม CREATE REWORK ยังกดไม่ได้ — ช่องที่เว็บบังคับยังไม่ครบ — ปิด popup แล้ว",
            }
        self.log("     กด CREATE REWORK")
        try:
            create_btn.click(timeout=RW_CLICK_TIMEOUT)
        except Exception as exc:
            self.dump_debug(f"create_rework: click failed {serial}")
            self._ana_click_dialog(dlg, RE_ANA_CANCEL_BTN)
            return {**meta, "kind": "NG", "picked": picked_str, "message": f"กดปุ่ม CREATE REWORK ไม่ได้ — ปิด popup แล้ว ({exc})"}

        closed, note = self._ana_wait_dialog_done(RE_RW_DIALOG)
        if not closed:
            err = _clean(self._ana_dialog().inner_text()) if self._ana_dialog().count() else ""
            self.dump_debug(f"create_rework: dialog stuck {serial}")
            self._ana_click_dialog(self._ana_dialog(), RE_ANA_CANCEL_BTN)
            return {**meta, "kind": "NG", "picked": picked_str, "message": f"กด CREATE REWORK แล้ว popup ไม่ปิด — เว็บไม่รับค่า ({err[:80]}) — ปิด popup แล้ว"}
        return {**meta, "kind": "REWORK_OK", "picked": picked_str, "message": f"สร้าง Rework แล้ว{' — ' + note if note else ''}"}

    def _rw_select_row(self, serial: str) -> bool:
        st = self.page.evaluate(JS_ANA_STATE)
        rows = [r for r in (st.get("rows") or []) if serial in str(r.get("serial") or "")]
        if not rows:
            rows = self._ana_search(serial)
        if not rows:
            return False
        row_loc = self.page.locator('[role="grid"]').first.locator(f'[role="row"][aria-rowindex="{rows[0]["rowindex"]}"]').first
        row_loc.locator('[role="gridcell"]').nth(1).click()
        return True

    def _rw_reload(self) -> bool:
        idx = int(self.page.evaluate(JS_RW_ROOT_IDX))
        if idx < 0:
            return False
        btn = self.page.locator(".MuiDataGrid-root").nth(idx).locator(SEL_RW_RELOAD).locator("visible=true").first
        if not btn.count():
            return False
        btn.click(timeout=RW_CLICK_TIMEOUT)
        time.sleep(RW_RELOAD_SETTLE)
        deadline = time.time() + RW_GRID_TIMEOUT
        while time.time() < deadline:
            if not self.page.evaluate(JS_RW_BUSY, idx):
                break
            time.sleep(0.15)
        return True

    def _rw_rows(self) -> list[dict[str, Any]]:
        try:
            res = self.page.evaluate(JS_RW_GRID)
            return res.get("rows") or []
        except Exception:
            return []

    def _rw_rows_wait(self) -> list[dict[str, Any]]:
        deadline = time.time() + RW_GRID_TIMEOUT
        while time.time() < deadline:
            rows = self._rw_rows()
            if rows:
                return rows
            time.sleep(0.2)
        return []

    def _rw_set_pass(self, serial: str, rowindex: str) -> tuple[bool, str]:
        btn = self.page.locator(f'[role="row"][aria-rowindex="{rowindex}"]').locator(SEL_RW_PENCIL).first
        if not btn.count():
            return False, "ไม่เจอดินสอของแถวนี้"
        btn.click()
        dlg, txt = self._ana_wait_dialog(RE_RW_RESULT_DIALOG)
        if dlg is None:
            self.dump_debug(f"rework pass: wrong dialog {serial}")
            return False, f"popup ไม่ใช่ Update Result After Rework ({txt[:80]})"
        if serial not in txt.replace(" ", ""):
            self.dump_debug(f"rework pass: serial mismatch {serial}")
            self._ana_click_dialog(dlg, RE_ANA_CANCEL_BTN)
            return False, f"popup ไม่ใช่ serial นี้ — ปิดทิ้งแล้ว ({txt[:80]})"
        if not self._ana_click_dialog(dlg, RE_RW_PASS_BTN):
            self.dump_debug(f"rework pass: no pass button {serial}")
            self._ana_click_dialog(dlg, RE_ANA_CANCEL_BTN)
            return False, "หาปุ่ม Pass ใน popup ไม่เจอ"
        closed, note = self._ana_wait_dialog_done(RE_RW_RESULT_DIALOG)
        if not closed:
            self.dump_debug(f"rework pass: dialog stuck {serial}")
            self._ana_click_dialog(dlg, RE_ANA_CANCEL_BTN)
            return False, "กด Pass แล้ว popup ไม่ปิด"
        return True, note

    def rework_pass_all(self, serial: str) -> dict[str, Any]:
        """ขั้น 12-13: เลือกแถว -> กด RELOAD ตาราง Rework S/N -> กดดินสอทุกแถวแล้วกด Pass"""
        if not self._rw_select_row(serial):
            return {"kind": "NG", "message": "เลือกแถวใน Analyze PCBs ไม่ได้ — ตาราง Rework ไม่โหลด"}
        if self._rw_reload():
            self.log("    กด RELOAD ตาราง Rework S/N")
        else:
            self.log("    ⚠ ไม่เจอปุ่ม RELOAD ของตาราง Rework S/N — อ่านตารางไปเลย")
        rows = self._rw_rows_wait()
        if not rows:
            return {"kind": "NO_REWORK_ROW", "rework_rows": 0, "rework_pass": 0, "message": "ตาราง Rework S/N ไม่มีแถวให้กด Pass"}
        self.log(f"    เจอ {len(rows)} แถวในตาราง Rework S/N")
        done_rows: set[str] = set()
        passed = 0
        errs: list[str] = []
        for _ in range(RW_MAX_ROWS):
            cur = self._rw_rows()
            target = next((r for r in cur if r.get("pencil") and str(r.get("rowindex")) not in done_rows), None)
            if not target:
                break
            ridx = str(target["rowindex"])
            done_rows.add(ridx)
            ok, msg = self._rw_set_pass(serial, ridx)
            if ok:
                passed += 1
                self.log(f"    ✓ Pass แถวที่ {ridx}  (เดิม After={target.get('after', '')})")
            else:
                errs.append(f"แถวที่ {ridx}: {msg}")
                self.log(f"    ✗ แถวที่ {ridx}: {msg}")
            time.sleep(0.25)

        total_r = len(rows)
        if errs:
            return {
                "kind": "NG",
                "rework_rows": total_r,
                "rework_pass": passed,
                "message": f"กด Pass ได้ {passed}/{total_r} แถว — {' ; '.join(errs)}",
            }
        return {"kind": "OK", "rework_rows": total_r, "rework_pass": passed, "message": f"กด Pass ครบ {passed} แถว"}

    # ================================================================
    # 4) Production — Trace Record (/traceability/traceRecord)
    # ================================================================

    def _wait_trace_or_login(self, timeout: float = PAGE_LOAD_TIMEOUT) -> str | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._visible(SEL_TRACK_INPUT):
                return "trace"
            if self._visible(SEL_PASSWORD):
                return "login"
            time.sleep(0.2)
        return None

    def open_trace_record(self) -> None:
        self.ensure_browser()
        target = self._url(TRACE_RECORD_PATH)
        if TRACE_RECORD_PATH.lower() not in (self.page.url or "").lower():
            self.log(f"  ไปหน้า {target}")
            self.page.goto(target)
        found = self._wait_trace_or_login(PAGE_LOAD_TIMEOUT)
        if found == "login":
            self._login()
            if TRACE_RECORD_PATH.lower() not in (self.page.url or "").lower():
                self.page.goto(target)
            found = self._wait_trace_or_login(PAGE_LOAD_TIMEOUT)
            if found != "trace":
                raise RuntimeError("login แล้วแต่เข้าหน้า Trace Record ไม่ได้ — user นี้อาจไม่มีสิทธิ์")
        elif found != "trace":
            raise RuntimeError("หน้า Trace Record โหลดไม่ขึ้น (ไม่เจอช่อง Tracking Scan)")
        self.log(f"✓ อยู่หน้า {TRACE_RECORD_PATH}")

    def trace_info(self) -> dict[str, str]:
        return self.page.evaluate(
            """(labels) => {
                const out = {};
                document.querySelectorAll('p').forEach(p => {
                    const t = p.textContent.trim();
                    if (labels.includes(t) && p.parentElement)
                        out[t] = p.parentElement.textContent.trim().slice(t.length).trim();
                });
                return out;
            }""",
            list(TRACE_INFO_LABELS),
        )

    def trace_state(self) -> dict[str, Any]:
        return self.page.evaluate(JS_TRACE_STATE)

    def sn_mode(self) -> dict[str, Any]:
        try:
            return self.page.evaluate(JS_SN_MODE)
        except Exception:
            return {"found": False, "mode": None, "label": "", "disabled": True}

    def ensure_manual(self) -> None:
        """สลับช่อง S/N เป็น Manual; ยืนยันไม่ได้ = หยุดเพื่อความปลอดภัย"""
        st = self.sn_mode()
        if st.get("mode") == "manual" and not st.get("disabled"):
            self.log("  S/N: Manual อยู่แล้ว")
            return
        if not st.get("found"):
            self.dump_debug("หาสวิตช์ Auto/Manual ไม่เจอ")
            raise RuntimeError("หาสวิตช์ Auto/Manual ของช่อง S/N ไม่เจอ — หยุดเพื่อความปลอดภัย")
        sw = self.page.locator(XPATH_SN_SWITCH).first
        if not sw.count():
            self.dump_debug("กดสวิตช์ Auto/Manual ไม่ได้")
            raise RuntimeError("กดสวิตช์ Auto/Manual ไม่ได้ — หยุดเพื่อความปลอดภัย")
        sw.click(force=True)
        deadline = time.time() + 4.0
        while time.time() < deadline:
            st = self.sn_mode()
            if st.get("mode") == "manual" and not st.get("disabled"):
                self.log(f"  S/N: {st.get('label', 'Manual')} (สลับจาก Auto แล้ว)")
                return
            time.sleep(POLL)
        self.dump_debug(f"สลับเป็น Manual ไม่สำเร็จ (ตอนนี้ = {st})")
        raise RuntimeError("สลับช่อง S/N เป็น Manual ไม่สำเร็จ — หยุดเพื่อความปลอดภัย")

    def _trace_fill(self, selector: str, value: str, what: str) -> None:
        box = self.page.locator(selector).first
        if not box.count():
            self.dump_debug(f"หาช่อง {what} ไม่เจอ")
            raise RuntimeError(f"หาช่อง {what} ในหน้า Trace Record ไม่เจอ")
        box.fill("")
        box.fill(value)
        if _clean(box.input_value()) != value:
            raise RuntimeError(f"ใส่ {what} ไม่ตรง (ในช่อง = '{box.input_value()}')")
        self.log(f"  {what} -> {value}")

    def set_lot(self, lot: str) -> None:
        self._trace_fill(XPATH_LOT_INPUT, lot, "Lot")

    def set_tracking(self, tracking: str) -> None:
        self._trace_fill(SEL_TRACK_INPUT, tracking, "Tracking Scan")
        self.page.locator(SEL_TRACK_INPUT).first.press("Enter")

    def click_new(self) -> None:
        btn = self.page.locator(XPATH_NEW_BTN).first
        if not btn.count():
            self.dump_debug("หาปุ่ม new ไม่เจอ")
            raise RuntimeError("หาปุ่ม new ข้างช่อง Tracking Scan ไม่เจอ")
        lbl = _clean(btn.inner_text()).lower()
        if "new" not in lbl:
            raise RuntimeError(f"ปุ่มข้างช่อง Tracking ไม่ใช่ new ('{lbl}') — หยุดเพื่อความปลอดภัย")
        btn.click()
        self.log("  กดปุ่ม NEW")

    def _trace_process_combo(self):
        for sel in (XPATH_TRACE_PROCESS, XPATH_PROCESS_COMBO):
            loc = self.page.locator(sel).first
            try:
                if loc.count() and loc.is_visible():
                    return loc
            except Exception:
                continue
        self.dump_debug("หาช่อง Process ใน Job Configuration ไม่เจอ")
        raise RuntimeError("หาช่อง Process ใน Job Configuration ไม่เจอ")

    def trace_process(self) -> str:
        return _clean(self._trace_process_combo().inner_text())

    def read_trace_processes(self) -> list[str]:
        self._trace_process_combo().click()
        self.page.locator(SEL_OPTION).first.wait_for(state="visible", timeout=5000)
        opts = [_clean(t) for t in self.page.locator(SEL_OPTION).all_inner_texts() if _clean(t)]
        self.page.keyboard.press("Escape")
        try:
            self.page.locator('ul[role="listbox"]').first.wait_for(state="hidden", timeout=2000)
        except Exception:
            pass
        self.trace_process_options = opts
        return opts

    def select_trace_process(self, name: str) -> None:
        if self.trace_process() == name:
            self.log(f"  Process (Job Configuration): {name} (อยู่แล้ว)")
            return
        self._trace_process_combo().click()
        self.page.locator(SEL_OPTION).filter(has_text=re.compile(rf"^\s*{re.escape(name)}\s*$")).first.click()
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if self.trace_process() == name:
                self.log(f"  Process (Job Configuration) -> {name}")
                return
            time.sleep(POLL)
        raise RuntimeError(f"เลือก Process '{name}' ไม่สำเร็จ (ตอนนี้เป็น '{self.trace_process()}')")

    def trace_dialog(self) -> tuple[str | None, str]:
        dlg = self.page.locator(SEL_DIALOG).first
        if not dlg.count():
            return None, ""
        try:
            txt = _clean(dlg.inner_text())
            btns = dlg.locator("button:visible")
            labels = [_clean(t) for t in btns.all_inner_texts()]
        except Exception:
            return None, ""
        if not labels:
            return "info", txt
        for i, lb in enumerate(labels):
            if RE_ACK_BTN.match(lb) or RE_CONFIRM_BTN.match(lb):
                self.log(f"  [popup] '{txt}'  -> กด '{lb}'")
                btns.nth(i).click()
                try:
                    dlg.wait_for(state="hidden", timeout=4000)
                except Exception:
                    pass
                return "ack", txt
        return "unknown", f"{txt} ปุ่ม {labels}"

    def _sn_row(self, serial: str) -> dict[str, Any] | None:
        for edge in (None, "bottom", "top"):
            for r in reversed(self._grid_rows(edge)):
                if any(serial in _clean(str(v)) for _, v in r.items()):
                    return r
        return None

    def submit_trace_serial(self, serial: str) -> tuple[str, str] | None:
        before = self.trace_state()
        if before.get("tracking", -1) == 0:
            raise TrackingClosed("Tracking ในเว็บปิดไปแล้ว")
        if not before.get("snEnabled"):
            self.dump_debug("ช่อง S/N ใช้ไม่ได้")
            raise RuntimeError("ช่อง S/N ยังใส่ไม่ได้ (ยังเป็น Auto หรือยังไม่ได้กด NEW)")
        box = self.page.locator(SEL_SN_INPUT).first
        box.fill("")
        box.fill(serial)
        if _clean(box.input_value()) != serial:
            raise RuntimeError(f"ใส่ serial ไม่ตรง (ในช่อง = '{box.input_value()}')")
        box.press("Enter")

        deadline = time.time() + RESULT_TIMEOUT
        ack_msg = ""
        while time.time() < deadline:
            if self.flags.should_abort_now():
                return None
            st = self.trace_state()
            if st.get("dialog"):
                kind, txt = self.trace_dialog()
                if kind == "unknown":
                    self.dump_debug(f"unknown popup (trace): {txt}")
                    raise RuntimeError(f"เจอ popup ที่ไม่รู้จัก: '{txt}' — หยุดให้ตรวจเอง")
                if kind in ("ack", "info"):
                    ack_msg = txt
                    deadline = min(deadline, time.time() + ACK_GRACE)
            if st.get("ok", 0) > before.get("ok", 0):
                row = self._sn_row(serial) or {}
                return "OK", _clean(ack_msg or row.get("result") or "Pass")
            if st.get("ng", 0) > before.get("ng", 0):
                row = self._sn_row(serial) or {}
                return "NG", _clean(ack_msg or row.get("result") or "NG")
            if st.get("rows", -1) > before.get("rows", -1):
                row = self._sn_row(serial)
                msg = _clean(ack_msg or (row.get("result") if row else "(ไม่เจอในตาราง)"))
                status = "NG" if RE_TRACE_NG.search(msg) else "OK"
                return status, msg
            time.sleep(POLL)
        if ack_msg:
            status = "NG" if RE_TRACE_NG.search(ack_msg) else "OK"
            return status, ack_msg
        self.dump_debug(f"timeout serial {serial} (trace)")
        return "TIMEOUT", "ไม่มีผลลัพธ์"


# --------------------------------------------------------------------
# Mock Backend (สำหรับทดสอบระบบทั้งหมดโดยไม่ต้องต่อ Chrome / เว็บจริง)
# --------------------------------------------------------------------


class MockAutoSiixWeb:
    """จำลองการทำงานของ AutoSiixWeb ครบทั้ง 4 โหมด เพื่อทดสอบทุกสายงานและไฟล์ผลลัพธ์"""

    def __init__(self, log: Callable[[str], None] = print, flags: AutoStopFlags | None = None):
        self.log = log
        self.flags = flags or AutoStopFlags()
        self.process_options = list(DEFAULT_PROCESSES)
        self.trace_process_options = list(DEFAULT_PROCESSES)
        self._proc = DEFAULT_PROCESSES[0]
        self._mode = "single"

    def __enter__(self) -> MockAutoSiixWeb:
        return self

    def __exit__(self, *exc) -> None:
        pass

    def open_sn_cancel(self) -> None:
        self.log("✓ [MOCK] อยู่หน้า /traceability/snCancel")

    def session_info(self) -> dict[str, str]:
        return {"Station": "MOCK-ST-01", "Employee": "mock.user", "Status": "Online"}

    def read_process_options(self) -> list[str]:
        return list(self.process_options)

    def current_process(self) -> str:
        return self._proc

    def select_process(self, name: str) -> None:
        self._proc = name

    def set_cancel_mode(self, mode: str) -> None:
        self._mode = mode

    def cancel_mode(self) -> str:
        return self._mode

    def submit_serial(self, serial: str) -> str | None:
        if self.flags.should_abort_now():
            return None
        if serial.endswith("99"):
            return "Already cancelled"
        if serial.endswith("88"):
            return "Error: serial not found"
        return f"Cancelled {serial} successfully"

    def open_trace_record(self) -> None:
        self.log("✓ [MOCK] อยู่หน้า /traceability/traceRecord")

    def trace_info(self) -> dict[str, str]:
        return {"Station Name": "MOCK-PROD-01", "Employee": "mock.prod", "Status": "Ready"}

    def read_trace_processes(self) -> list[str]:
        return list(self.trace_process_options)

    def select_trace_process(self, name: str) -> None:
        self._proc = name

    def set_lot(self, lot: str) -> None:
        self.log(f"  [MOCK] Lot -> {lot}")

    def set_tracking(self, tracking: str) -> None:
        self.log(f"  [MOCK] Tracking Scan -> {tracking}")

    def click_new(self) -> None:
        self.log("  [MOCK] กดปุ่ม NEW")

    def ensure_manual(self) -> None:
        self.log("  [MOCK] S/N: Manual")

    def trace_state(self) -> dict[str, Any]:
        return {"rows": 0, "dialog": False, "ok": 0, "ng": 0, "tracking": 1, "snEnabled": True}

    def submit_trace_serial(self, serial: str) -> tuple[str, str] | None:
        if self.flags.should_abort_now():
            return None
        if serial.endswith("77"):
            return "NG", "Transition not allowed tracking 9999999999 -> 9999000001"
        if serial.endswith("66"):
            return "NG", "Already passed limit for process CUT"
        return "OK", "Pass"

    def open_trace_inquiry(self) -> None:
        pass

    def trace_inquiry(self, serial: str) -> list[dict[str, Any]]:
        if serial.endswith("77"):
            return [{"serial": serial, "model": "DEMO-MODEL-001", "tracking": "9999999999", "process": self._proc, "resultDesc": "Pass", "stationName": "ST1", "lot": "0001"}]
        return [{"serial": serial, "model": "DEMO-MODEL-001", "tracking": "9999000001", "process": self._proc, "resultDesc": "Pass", "stationName": "ST1", "lot": "0001"}]

    def open_trace_analysis(self) -> None:
        self.log("✓ [MOCK] อยู่หน้า /traceability/analysis")

    def analysis_one(self, serial: str) -> dict[str, Any]:
        if serial.endswith("00"):
            return {"kind": "NOT_FOUND", "message": "ค้นไม่เจอ serial นี้ในหน้า Analysis"}
        if serial.endswith("11"):
            return {"kind": "NO_PENCIL", "message": "แถวนี้ไม่มีดินสอ (แก้ไขไม่ได้) — ข้าม", "model": "DEMO-MODEL-001", "tracking": "9999000001", "process": "ANALYZE", "result": "Pass"}
        return {"kind": "OK", "message": "กด Update แล้ว", "model": "DEMO-MODEL-001", "tracking": "9999000001", "process": "ANALYZE", "result": "Fail"}

    def analyze_fail(self, serial: str, error_msg: str) -> str:
        return f"Analyze Fail OK ({error_msg})"

    def create_rework(self, serial: str, cfg: dict[str, Any]) -> dict[str, Any]:
        if serial.endswith("00"):
            return {"kind": "NOT_FOUND", "message": "ค้นไม่เจอ serial นี้หลังกด Analyze Fail"}
        picked = f"Position={cfg.get('position', '')}  Defect Symptom={cfg.get('defect', '')}  Rework Action={cfg.get('action', '')}"
        return {"kind": "REWORK_OK", "model": "DEMO-MODEL-001", "tracking": "9999000001", "picked": picked, "message": "สร้าง Rework แล้ว"}

    def rework_pass_all(self, serial: str) -> dict[str, Any]:
        return {"kind": "OK", "rework_rows": 1, "rework_pass": 1, "message": "กด Pass ครบ 1 แถว"}

    def dump_debug(self, reason: str) -> None:
        pass


# --------------------------------------------------------------------
# 4 Worker Loops (ตรงตามขั้นตอน AutoSIIXTool v40 ครบทุกบรรทัด)
# --------------------------------------------------------------------


def open_tracking(web: Any, cfg: dict[str, Any], prefix: str, lot: str, tracking: str) -> None:
    """ตั้งค่าหน้า Trace Record ให้พร้อมยิง serial ของ Tracking นี้"""
    judge = cfg.get("judge") or PROC_FROM_WEB
    if judge != PROC_FROM_WEB:
        web.select_trace_process(judge)
    web.set_lot(lot)
    web.set_tracking(prefix)
    deadline = time.time() + RESULT_TIMEOUT
    clicked_new = False
    while time.time() < deadline:
        st = web.trace_state()
        if st.get("dialog"):
            kind, txt = web.trace_dialog()
            if kind == "unknown":
                web.dump_debug(f"unknown popup หลังเปิด Tracking: {txt}")
                raise RuntimeError(f"เจอ popup ที่ไม่รู้จัก: '{txt}' — หยุดให้ตรวจเอง")
            if txt:
                web.log(f"  เว็บแจ้ง: {txt}")
        if st.get("tracking", -1) > 0:
            web.ensure_manual()
            return
        if not clicked_new:
            web.click_new()
            clicked_new = True
        time.sleep(POLL)
    raise RuntimeError(f"เปิด Tracking {tracking} ไม่ได้ — ตรวจเลขในเว็บ")


def run_trace_record_job(
    web: Any,
    jobs: list[dict[str, Any]],
    cfg: dict[str, Any],
    log_dir: str | Path,
    log: Callable[[str], None] = print,
    progress_cb: Callable[[int, int, str], None] | None = None,
    job_status_cb: Callable[[str, str], None] | None = None,
    flags: AutoStopFlags | None = None,
) -> dict[str, Any]:
    """โหมด Production — Trace Record (รันทีละ Tracking, รอบ 2 สำหรับ TIMEOUT/NG, Auto-Verify)"""
    flags = flags or getattr(web, "flags", AutoStopFlags())
    grouped = group_jobs(jobs)
    total_sns = sum(len(s["serials"]) for g in grouped for s in g["sets"])
    results: list[dict[str, Any]] = []
    done = 0

    log("===== Production — Trace Record =====")
    web.open_trace_record()
    info = web.trace_info()
    log(f"  Station={info.get('Station Name', '-')}  Employee={info.get('Employee', '-')}")
    opts = web.read_trace_processes()
    judge = cfg.get("judge") or PROC_FROM_WEB
    if judge != PROC_FROM_WEB and opts and judge not in opts:
        raise RuntimeError(f"ไม่มี Process '{judge}' ในหน้า Trace Record")
    log(f"▶ Judge: {judge}  |  {len(grouped)} Tracking  |  รวม {total_sns} ตัว")

    def shoot(serial: str, tracking: str, label: str, rnd: int) -> str:
        if len(serial) != SERIAL_LENGTH:
            log(f"  {label} {serial}  – ข้าม (ยาว {len(serial)} หลัก)")
            results.append({"time": datetime.now().strftime("%H:%M:%S"), "tracking": tracking, "serial": serial, "kind": "SKIP", "reason": f"ยาว {len(serial)} หลัก", "message": "", "round": rnd})
            return "SKIP"
        res = web.submit_trace_serial(serial)
        if res is None:
            log(f"  {label} {serial}  ■ ถูกสั่งหยุดระหว่างทำ")
            results.append({"time": datetime.now().strftime("%H:%M:%S"), "tracking": tracking, "serial": serial, "kind": "ABORT", "reason": "ถูกสั่งหยุดระหว่างทำ", "message": "", "round": rnd})
            return "ABORT"
        kind, reason = classify_result(*res)
        icon = KIND_ICON.get(kind, "?")
        log(f"  {label}  {serial}  Tracking {tracking}  {icon} {reason}")
        results.append({"time": datetime.now().strftime("%H:%M:%S"), "tracking": tracking, "serial": serial, "kind": kind, "reason": reason, "message": res[1], "round": rnd})
        return kind

    aborted = False
    for g_idx, g in enumerate(grouped, start=1):
        if flags.should_abort_now():
            aborted = True
            break
        trk = g["tracking"]
        sets = g["sets"]
        prefix, lot = split_tracking(trk)
        log(f"━━━ [{g_idx}/{len(grouped)}]  Tracking {trk}  ({len(sets)} ชุด)  ━━━")
        open_tracking(web, cfg, prefix, lot, trk)

        retry_list: list[str] = []
        for s_idx, s in enumerate(sets, start=1):
            jid = str(s.get("id") or f"job{s_idx}")
            if job_status_cb:
                job_status_cb(jid, "กำลังทำ…")
            sns = list(s["serials"])
            log(f"  ── ชุดที่ {s_idx}/{len(sets)} ({len(sns)} ตัว)  {s.get('file', '')} ──")
            set_ok = 0
            for idx, sn in enumerate(sns, start=1):
                if flags.should_abort_now():
                    aborted = True
                    break
                label = f"{idx}/{len(sns)}"
                try:
                    kind = shoot(sn, trk, label, 1)
                except TrackingClosed:
                    log("  ⚠ Tracking ในเว็บปิดไปเอง — เปิดใหม่แล้วทำตัวนี้ต่อ")
                    open_tracking(web, cfg, prefix, lot, trk)
                    kind = shoot(sn, trk, label, 1)
                if kind == "ABORT":
                    aborted = True
                    break
                if kind in ("OK", "WARN"):
                    set_ok += 1
                elif kind in RETRY_KINDS:
                    retry_list.append(sn)
                done += 1
                if progress_cb:
                    progress_cb(done, total_sns, f"Tracking {trk} · {label}")
            if job_status_cb:
                job_status_cb(jid, f"ผ่าน {set_ok}/{len(sns)}" if not aborted else "หยุดกลางคัน")
            if aborted:
                break

        # รอบ 2 สำหรับ TIMEOUT / NG
        if retry_list and not aborted:
            log(f"  ↻ รอบ 2: ลองใหม่ {len(retry_list)} ตัว")
            for idx, sn in enumerate(retry_list, start=1):
                if flags.should_abort_now():
                    aborted = True
                    break
                try:
                    shoot(sn, trk, f"รอบ2 {idx}/{len(retry_list)}", 2)
                except TrackingClosed:
                    log("  ⚠ Tracking ในเว็บปิดไปเอง — เปิดใหม่แล้วลองต่อ")
                    open_tracking(web, cfg, prefix, lot, trk)
                    shoot(sn, trk, f"รอบ2 {idx}/{len(retry_list)}", 2)

        if not aborted and g_idx < len(grouped):
            try:
                web.click_new()
                time.sleep(0.3)
            except Exception:
                pass

    files = save_prod_results(log_dir, results)
    log(f"💾 ผลทั้งหมด: {files['csv']}")
    if "not_ok" in files:
        log(f"💾 ตัวที่ไม่ผ่าน: {files['not_ok']}")

    # ตรวจซ้ำอัตโนมัติใน TRACE INQUIRY
    verify_rows: list[dict[str, Any]] = []
    verify_files: dict[str, str] = {}
    if cfg.get("verify", True) and results and not flags.emergency:
        log("══════════ ตรวจซ้ำอีกรอบ (ค้นในเว็บ) ══════════")
        try:
            web.open_trace_inquiry()
            unique_pairs = list(dict.fromkeys((r["serial"], r["tracking"]) for r in results if r["kind"] != "SKIP"))
            for i, (sn, trk) in enumerate(unique_pairs, start=1):
                if flags.should_abort_now():
                    log("  (ถูกสั่งหยุดระหว่างตรวจซ้ำ)")
                    break
                try:
                    api_rows = web.trace_inquiry(sn)
                    verdict, detail, matched = check_one(api_rows, trk, judge)
                except Exception as exc:
                    verdict, detail, matched = "ค้นไม่ได้", str(exc), []
                log(f"  {i}/{len(unique_pairs)} {sn}  {VERIFY_ICON.get(verdict, '?')} {verdict} — {detail}")
                verify_rows.append({"serial": sn, "tracking": trk, "verdict": verdict, "detail": detail, "rows": matched})
                if progress_cb:
                    progress_cb(i, len(unique_pairs), f"ตรวจซ้ำ {i}/{len(unique_pairs)}")
            if verify_rows:
                verify_files = save_verify_files(log_dir, verify_rows)
                log(f"💾 ผลตรวจซ้ำ: {verify_files.get('csv', '')}")
                log(f"💾 Excel ตรวจซ้ำ (ชีทละ MODEL): {verify_files.get('xlsx', '')}")
        except Exception as exc:
            log(f"⚠ ตรวจซ้ำไม่สำเร็จ: {exc}")

    ok_cnt = sum(1 for r in results if r["kind"] in ("OK", "WARN"))
    log("===== หยุดทำงาน =====")
    return {
        "total": len(results),
        "ok": ok_cnt,
        "results": results,
        "files": files,
        "verify": verify_rows,
        "verify_files": verify_files,
        "aborted": aborted,
    }


def run_cancel_sn_job(
    web: Any,
    serials: list[str],
    cfg: dict[str, Any],
    log_dir: str | Path,
    log: Callable[[str], None] = print,
    progress_cb: Callable[[int, int, str], None] | None = None,
    flags: AutoStopFlags | None = None,
) -> dict[str, Any]:
    """โหมด Engineer — Cancel SN (/traceability/snCancel)"""
    flags = flags or getattr(web, "flags", AutoStopFlags())
    log("===== Cancel SN (เว็บ) =====")
    web.open_sn_cancel()
    info = web.session_info()
    log(f"  Station={info.get('Station', '-')}  Employee={info.get('Employee', '-')}  Status={info.get('Status', '-')}")
    opts = web.read_process_options()
    log(f"  Process ในเว็บ: {' → '.join(opts)}")

    start_proc = cfg.get("start_process") or PROC_FROM_WEB
    if start_proc == PROC_FROM_WEB:
        start_proc = web.current_process()
    elif opts and start_proc not in opts:
        raise RuntimeError(f"ไม่มี Process '{start_proc}' ในเว็บ")
    else:
        web.select_process(start_proc)

    cmode = cfg.get("cancel_mode") or "web"
    if cmode in ("single", "cascade"):
        web.set_cancel_mode(cmode)
    try_next = bool(cfg.get("try_next", True))
    stop_after_one = bool(cfg.get("stop_after_one", False))
    log(f"▶ เริ่มที่ Process: {start_proc}  |  Cancel Mode: {web.cancel_mode()}  |  ลอง process ถัดไป: {'เปิด' if try_next else 'ปิด'}")

    results: list[tuple[str, str, str, str, str]] = []
    ok_cnt = 0
    total = len(serials)
    start_idx = opts.index(start_proc) if start_proc in opts else 0

    for idx, raw_sn in enumerate(serials, start=1):
        if flags.should_abort_now():
            break
        sn = raw_sn.strip()
        if len(sn) != SERIAL_LENGTH:
            log(f"  ⚠ {sn} ความยาว {len(sn)} หลัก (ต้อง {SERIAL_LENGTH}) — ข้าม")
            results.append((datetime.now().strftime("%H:%M:%S"), sn, start_proc, "SKIP", f"ความยาว {len(sn)} หลัก"))
            continue

        proc_chain = opts[start_idx:] if try_next and opts else [start_proc]
        status, used_proc, message = "FAIL", start_proc, ""
        for p_i, proc in enumerate(proc_chain):
            if flags.should_abort_now():
                status = "ABORT"
                message = "ถูกสั่งหยุดระหว่างทำ"
                break
            if p_i > 0:
                log(f"  ลอง process ถัดไป: {proc}")
            web.select_process(proc)
            used_proc = proc
            msg = web.submit_serial(sn)
            if msg is None:
                status, message = "ABORT", "ถูกสั่งหยุดระหว่างทำ"
                break
            log(f"  [{proc}] ผล: {msg}")
            if RE_ALREADY.search(msg):
                status, message = "ALREADY", msg
                if try_next:
                    continue
                break
            if RE_SUCCESS.search(msg):
                status, message = "OK", msg
                break
            status, message = "FAIL", msg
            break

        if status == "OK":
            ok_cnt += 1
        icon = {"OK": "✓", "ALREADY": "–", "FAIL": "✗", "ABORT": "■"}.get(status, "?")
        log(f"[{idx}/{total}] {sn}  {icon} {status} ({used_proc}) — {message}")
        results.append((datetime.now().strftime("%H:%M:%S"), sn, used_proc, status, message))
        if progress_cb:
            progress_cb(idx, total, f"{sn} · {status}")
        if status == "ABORT":
            break
        if stop_after_one:
            log("⏸ ตั้งไว้ให้หยุดหลังทำ 1 serial — ตรวจผลในเว็บก่อนรันต่อ")
            break
        if BETWEEN_SERIAL_WAIT > 0:
            time.sleep(BETWEEN_SERIAL_WAIT)

    files = save_cancel_results(log_dir, results)
    log(f"💾 export ผลทั้งหมด: {files['csv']}")
    if "not_ok" in files:
        log(f"💾 export serial ที่ไม่สำเร็จ: {files['not_ok']}")
    log("===== หยุดทำงาน =====")
    return {"total": len(results), "ok": ok_cnt, "results": results, "files": files}


def run_engineer_analysis_job(
    web: Any,
    serials: list[str],
    log_dir: str | Path,
    log: Callable[[str], None] = print,
    progress_cb: Callable[[int, int, str], None] | None = None,
    flags: AutoStopFlags | None = None,
) -> dict[str, Any]:
    """โหมด Engineer — Trace Analysis (ค้น -> ดินสอ -> Update)"""
    flags = flags or getattr(web, "flags", AutoStopFlags())
    total = len(serials)
    log(f"🔬 Trace Analysis — {total} serial  (ค้น → ดินสอ → Update)")
    web.open_trace_analysis()

    rows_out: list[dict[str, Any]] = []
    ok_cnt = skip_cnt = ng_cnt = 0
    for idx, sn in enumerate(serials, start=1):
        if flags.should_abort_now():
            log("⏸ หยุดกลางคัน — ที่เหลือยังไม่ได้ทำ")
            break
        try:
            res = web.analysis_one(sn)
        except Exception as exc:
            web.dump_debug(f"analysis {sn}: {exc}")
            res = {"kind": "NG", "message": f"ผิดพลาด: {exc}"}
        kind = res.get("kind", "NG")
        if kind == "OK":
            ok_cnt += 1
        elif kind in ("NO_PENCIL", "NOT_FOUND"):
            skip_cnt += 1
        else:
            ng_cnt += 1
        icon = {"OK": "✓", "NO_PENCIL": "⚠", "NOT_FOUND": "⚠"}.get(kind, "✗")
        log(f"[{idx}/{total}] {sn}  {icon} {kind} — {res.get('message', '')}")
        if (res.get("rows") or 0) > 1:
            log(f"  ⚠ serial นี้เจอ {res['rows']} แถว — ใช้แถวแรกสุด")
        rows_out.append({"serial": sn, **res})
        if progress_cb:
            progress_cb(idx, total, f"ผ่าน {ok_cnt} · ข้าม {skip_cnt} · พลาด {ng_cnt}")

    csv_file = save_analysis_csv(log_dir, rows_out)
    log(f"💾 ไฟล์ผล: {csv_file}")
    log(f"สรุป Trace Analysis: ทำไป {len(rows_out)}/{total}  ✓ Update={ok_cnt}  ⚠ ข้าม={skip_cnt}  ✗ พลาด={ng_cnt}")
    return {"total": len(rows_out), "ok": ok_cnt, "skipped": skip_cnt, "ng": ng_cnt, "results": rows_out, "csv": csv_file}


def run_production_rework_job(
    web: Any,
    serials: list[str],
    cfg: dict[str, Any],
    log_dir: str | Path,
    log: Callable[[str], None] = print,
    progress_cb: Callable[[int, int, str], None] | None = None,
    flags: AutoStopFlags | None = None,
) -> dict[str, Any]:
    """โหมด Production — Trace Analysis / Rework 13 ขั้น (Analyze Fail -> Create Rework -> Pass ทุกแถว)"""
    flags = flags or getattr(web, "flags", AutoStopFlags())
    total = len(serials)
    err_msg = str(cfg.get("error_msg") or RW_ERROR_MSG).strip()
    pos_val = str(cfg.get("position") or "").strip()
    defect_val = str(cfg.get("defect") or RW_DEFECT).strip()
    action_val = str(cfg.get("action") or RW_ACTION).strip()
    if not defect_val or not action_val:
        raise RuntimeError("Defect Symptom กับ Rework Action เว็บบังคับ ต้องเลือกก่อน")

    log(f"🏭 Trace Analysis (Production) — {total} serial")
    log(f"   Error Message : {err_msg}")
    log(f"   Position      : {pos_val or '(ไม่ใส่)'}")
    log(f"   Defect Symptom: {defect_val}")
    log(f"   Rework Action : {action_val}")
    web.open_trace_analysis()

    rows_out: list[dict[str, Any]] = []
    ok_cnt = ng_cnt = 0

    for idx, sn in enumerate(serials, start=1):
        if flags.should_abort_now():
            log("⏸ หยุดกลางคัน — ที่เหลือยังไม่ได้ทำ")
            break
        log(f"[{idx}/{total}] {sn}")
        try:
            # ช่วง 1: Analyze Fail Before Process
            log("  1) Analyze Fail Before Process")
            try:
                af_note = web.analyze_fail(sn, err_msg)
                if af_note:
                    log(f"     เว็บตอบ: {af_note}")
            except Exception as exc:
                res = {"kind": "NG", "step": "analyze_fail", "message": f"Analyze Fail ไม่สำเร็จ: {exc}"}
            else:
                # ช่วง 2: Create Rework Record
                log("  2) Create Rework Record")
                cr = web.create_rework(sn, {"position": pos_val, "defect": defect_val, "action": action_val})
                if cr.get("kind") != "REWORK_OK":
                    res = {**cr, "step": "create_rework"}
                else:
                    # ช่วง 3: Update Result After Rework -> Pass ทุกแถว
                    log("  3) Update Result After Rework → Pass (ทุกแถว)")
                    pr = web.rework_pass_all(sn)
                    res = {**cr, **pr}
                    if pr.get("kind") == "OK":
                        res["message"] = f"ครบ 13 ขั้น — {pr.get('message', '')}"
        except Exception as exc:
            web.dump_debug(f"rework {sn}: {exc}")
            res = {"kind": "NG", "step": "?", "message": f"ผิดพลาด: {exc}"}

        kind = res.get("kind", "NG")
        if kind == "OK":
            ok_cnt += 1
        else:
            ng_cnt += 1
        icon = "✓" if kind == "OK" else ("⚠" if kind in ("NOT_FOUND", "NO_REWORK_BTN", "NO_REWORK_ROW") else "✗")
        log(f"  {icon} {kind} — {res.get('message', '')}")
        rows_out.append({"serial": sn, **res})
        if progress_cb:
            progress_cb(idx, total, f"ผ่าน {ok_cnt} · พลาด {ng_cnt}")

    csv_file = save_rework_csv(log_dir, rows_out)
    log(f"💾 ไฟล์ผล: {csv_file}")
    log(f"สรุป Trace Analysis (Production): ทำไป {len(rows_out)}/{total}  ✓ ครบ 13 ขั้น={ok_cnt}  ✗ ไม่ครบ={ng_cnt}")
    return {"total": len(rows_out), "ok": ok_cnt, "ng": ng_cnt, "results": rows_out, "csv": csv_file}
