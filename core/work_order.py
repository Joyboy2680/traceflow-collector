"""จัดการข้อมูล Work Order จากหน้า /traceability/trace#2 (TRACE WORK ORDER)

รองรับ:
1. ดึงข้อมูลและกด EXPORT อัตโนมัติผ่าน Playwright (เลือก WBS Element เช่น IEE, เลือก Process, กด EXPORT)
2. โหมดทดสอบ (Mock) สำหรับจำลองข้อมูลเหมือนหน้าเว็บจริง http://10.0.210.9/traceability/trace#2
3. นำเข้าไฟล์ CSV / Excel ที่ผู้ใช้กด EXPORT เองจากหน้าเว็บ
4. ค้นหาข้อมูล (Search) และสรุปผล (Summary KPI + แยกตาม Process / Tracking No) ใน SQLite
5. ส่งออกรายงาน CSV และ Excel (.xlsx)
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

from core import fetcher

WORK_ORDER_PATH = "/traceability/trace#2"

DEFAULT_WBS_OPTIONS = ["IEE", "19005419"]
DEFAULT_PROCESS_OPTIONS = [
    "EOL PRINT",
    "TIGHTNESS TEST",
    "DISPENSING SEALANT",
    "PRESS FIT",
    "CLEANING",
    "CLOSE HOUSING",
    "HEAT STAKING",
    "FINAL",
    "EOL TEST",
    "LOAD CARRIER",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS work_order_summary (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    wbs           TEXT NOT NULL,
    material      TEXT NOT NULL DEFAULT '',
    material_desc TEXT NOT NULL DEFAULT '',
    tracking_no   TEXT NOT NULL,
    process       TEXT NOT NULL,
    lots          INTEGER NOT NULL DEFAULT 0,
    quantity      INTEGER NOT NULL DEFAULT 0,
    updated_date  TEXT NOT NULL DEFAULT '',
    imported_at   TEXT NOT NULL,
    UNIQUE(wbs, material, tracking_no, process)
);

CREATE INDEX IF NOT EXISTS idx_wo_sum_wbs_proc ON work_order_summary(wbs, process);
CREATE INDEX IF NOT EXISTS idx_wo_sum_trk ON work_order_summary(tracking_no);

CREATE TABLE IF NOT EXISTS work_order_details (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    wbs          TEXT NOT NULL DEFAULT 'IEE',
    tracking_no  TEXT NOT NULL,
    process      TEXT NOT NULL,
    lot          TEXT NOT NULL,
    balance      TEXT NOT NULL DEFAULT '',
    balance_ok   INTEGER NOT NULL DEFAULT 0,
    balance_ng   INTEGER NOT NULL DEFAULT 0,
    updated_date TEXT NOT NULL DEFAULT '',
    imported_at  TEXT NOT NULL,
    UNIQUE(wbs, tracking_no, process, lot)
);

CREATE INDEX IF NOT EXISTS idx_wo_det_wbs_proc ON work_order_details(wbs, process);
CREATE INDEX IF NOT EXISTS idx_wo_det_trk ON work_order_details(tracking_no);
"""


def _now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def parse_int(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().replace(",", "")
    m = re.search(r"-?\d+", text)
    return int(m.group(0)) if m else 0


def parse_balance(value: Any) -> tuple[str, int, int]:
    """แปลงค่า Balance เช่น '1,076 / 0' -> ('1,076 / 0', 1076, 0)"""
    raw = str(value or "").strip()
    if not raw:
        return "0 / 0", 0, 0
    parts = [p.strip() for p in raw.split("/")]
    ok = parse_int(parts[0]) if len(parts) >= 1 else 0
    ng = parse_int(parts[1]) if len(parts) >= 2 else 0
    return f"{ok:,} / {ng:,}", ok, ng


def _norm_header(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").strip().lower())


def parse_work_order_csv_bytes(raw_bytes: bytes, default_wbs: str = "IEE") -> tuple[str, list[dict[str, Any]]]:
    """แปลงไฟล์ CSV ที่ Export จาก Work Order Summary หรือ Work Order Details

    คืนค่า (table_kind, rows) โดย table_kind เป็น 'summary' หรือ 'details'
    """
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp874", "latin-1"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw_bytes.decode("utf-8", errors="replace")

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return "summary", []

    header_map = {_norm_header(h): h for h in reader.fieldnames if h}
    is_summary = "material" in header_map or "quantity" in header_map or "lots" in header_map
    is_details = "lot" in header_map or "balance" in header_map

    def get_col(row: dict, *keys: str) -> str:
        for k in keys:
            orig = header_map.get(k)
            if orig is not None and row.get(orig) is not None:
                return str(row[orig]).strip()
        return ""

    rows: list[dict[str, Any]] = []
    if is_summary and not is_details:
        for row in reader:
            tracking_no = get_col(row, "trackingno", "tracking")
            process = get_col(row, "process")
            if not tracking_no and not process:
                continue
            rows.append(
                {
                    "wbs": get_col(row, "wbs", "wbselement") or default_wbs,
                    "material": get_col(row, "material", "itemcd"),
                    "material_desc": get_col(row, "materialdescription", "materialdesc", "description"),
                    "tracking_no": tracking_no,
                    "process": process,
                    "lots": parse_int(get_col(row, "lots", "lot")),
                    "quantity": parse_int(get_col(row, "quantity", "qty")),
                    "updated_date": get_col(row, "updateddate", "updatedat", "updateat"),
                }
            )
        return "summary", rows

    for row in reader:
        tracking_no = get_col(row, "trackingno", "tracking")
        process = get_col(row, "process")
        lot = get_col(row, "lot")
        if not tracking_no and not process and not lot:
            continue
        bal_text, bal_ok, bal_ng = parse_balance(get_col(row, "balance"))
        rows.append(
            {
                "wbs": get_col(row, "wbs", "wbselement") or default_wbs,
                "tracking_no": tracking_no,
                "process": process,
                "lot": lot,
                "balance": bal_text,
                "balance_ok": bal_ok,
                "balance_ng": bal_ng,
                "updated_date": get_col(row, "updateddate", "updatedat", "updateat"),
            }
        )
    return "details", rows


def parse_work_order_xlsx_bytes(raw_bytes: bytes, default_wbs: str = "IEE") -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """อ่านไฟล์ Excel (.xlsx) ที่มีชีท Work Order Summary และ/หรือ Work Order Details"""
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(raw_bytes), data_only=True)
    summary_rows: list[dict[str, Any]] = []
    details_rows: list[dict[str, Any]] = []

    for ws in wb.worksheets:
        all_rows = list(ws.iter_rows(values_only=True))
        if len(all_rows) < 2:
            continue
        headers = [str(c or "").strip() for c in all_rows[0]]
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        for r in all_rows[1:]:
            writer.writerow(["" if v is None else str(v) for v in r])
        kind, parsed = parse_work_order_csv_bytes(buf.getvalue().encode("utf-8"), default_wbs=default_wbs)
        if kind == "summary":
            summary_rows.extend(parsed)
        else:
            details_rows.extend(parsed)

    return summary_rows, details_rows


class WorkOrderStore:
    """Thread-safe SQLite store สำหรับข้อมูล Work Order Summary & Details"""

    def __init__(self, folder: str | Path):
        self.path = Path(folder) / "work_orders.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, timeout=30.0, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA busy_timeout = 30000")
            try:
                self.conn.execute("PRAGMA journal_mode = WAL")
                self.conn.execute("PRAGMA synchronous = NORMAL")
            except sqlite3.OperationalError:
                pass
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def upsert_summary(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        now = _now()
        with self._lock:
            self.conn.executemany(
                """
                INSERT INTO work_order_summary
                    (wbs, material, material_desc, tracking_no, process, lots, quantity, updated_date, imported_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(wbs, material, tracking_no, process) DO UPDATE SET
                    material_desc = excluded.material_desc,
                    lots          = excluded.lots,
                    quantity      = excluded.quantity,
                    updated_date  = excluded.updated_date,
                    imported_at   = excluded.imported_at
                """,
                [
                    (
                        str(r.get("wbs") or "IEE").strip(),
                        str(r.get("material") or "").strip(),
                        str(r.get("material_desc") or "").strip(),
                        str(r.get("tracking_no") or "").strip(),
                        str(r.get("process") or "").strip(),
                        parse_int(r.get("lots")),
                        parse_int(r.get("quantity")),
                        str(r.get("updated_date") or "").strip(),
                        now,
                    )
                    for r in rows
                ],
            )
            self.conn.commit()
        return len(rows)

    def upsert_details(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        now = _now()
        with self._lock:
            self.conn.executemany(
                """
                INSERT INTO work_order_details
                    (wbs, tracking_no, process, lot, balance, balance_ok, balance_ng, updated_date, imported_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(wbs, tracking_no, process, lot) DO UPDATE SET
                    balance      = excluded.balance,
                    balance_ok   = excluded.balance_ok,
                    balance_ng   = excluded.balance_ng,
                    updated_date = excluded.updated_date,
                    imported_at  = excluded.imported_at
                """,
                [
                    (
                        str(r.get("wbs") or "IEE").strip(),
                        str(r.get("tracking_no") or "").strip(),
                        str(r.get("process") or "").strip(),
                        str(r.get("lot") or "").strip(),
                        str(r.get("balance") or "").strip(),
                        parse_int(r.get("balance_ok")),
                        parse_int(r.get("balance_ng")),
                        str(r.get("updated_date") or "").strip(),
                        now,
                    )
                    for r in rows
                ],
            )
            self.conn.commit()
        return len(rows)

    def clear(self) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM work_order_summary")
            self.conn.execute("DELETE FROM work_order_details")
            self.conn.commit()

    def _build_where(
        self,
        wbs: str = "",
        process: str = "",
        tracking_no: str = "",
        material: str = "",
        lot: str = "",
        query: str = "",
        is_summary: bool = True,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if wbs.strip():
            clauses.append("UPPER(wbs) = UPPER(?)")
            params.append(wbs.strip())
        if process.strip():
            clauses.append("UPPER(process) = UPPER(?)")
            params.append(process.strip())
        if tracking_no.strip():
            clauses.append("tracking_no LIKE ?")
            params.append(f"%{tracking_no.strip()}%")
        if is_summary and material.strip():
            clauses.append("(material LIKE ? OR material_desc LIKE ?)")
            params.extend([f"%{material.strip()}%", f"%{material.strip()}%"])
        if not is_summary and lot.strip():
            clauses.append("lot LIKE ?")
            params.append(f"%{lot.strip()}%")
        if query.strip():
            like = f"%{query.strip()}%"
            if is_summary:
                clauses.append(
                    "(wbs LIKE ? OR material LIKE ? OR material_desc LIKE ? OR tracking_no LIKE ? OR process LIKE ? OR updated_date LIKE ?)"
                )
                params.extend([like, like, like, like, like, like])
            else:
                clauses.append(
                    "(wbs LIKE ? OR tracking_no LIKE ? OR process LIKE ? OR lot LIKE ? OR balance LIKE ? OR updated_date LIKE ?)"
                )
                params.extend([like, like, like, like, like, like])
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return where, params

    def search(
        self,
        wbs: str = "",
        process: str = "",
        tracking_no: str = "",
        material: str = "",
        lot: str = "",
        query: str = "",
        limit: int = 200,
        offset: int = 0,
    ) -> dict[str, Any]:
        with self._lock:
            sum_where, sum_params = self._build_where(
                wbs=wbs, process=process, tracking_no=tracking_no, material=material, query=query, is_summary=True
            )
            det_where, det_params = self._build_where(
                wbs=wbs, process=process, tracking_no=tracking_no, lot=lot, query=query, is_summary=False
            )

            sum_total = self.conn.execute(
                f"SELECT COUNT(*) FROM work_order_summary{sum_where}", sum_params
            ).fetchone()[0]
            det_total = self.conn.execute(
                f"SELECT COUNT(*) FROM work_order_details{det_where}", det_params
            ).fetchone()[0]

            sum_rows = [
                dict(r)
                for r in self.conn.execute(
                    f"""
                    SELECT wbs, material, material_desc, tracking_no, process, lots, quantity, updated_date, imported_at
                    FROM work_order_summary{sum_where}
                    ORDER BY updated_date DESC, tracking_no ASC, process ASC
                    LIMIT ? OFFSET ?
                    """,
                    [*sum_params, limit, offset],
                ).fetchall()
            ]
            det_rows = [
                dict(r)
                for r in self.conn.execute(
                    f"""
                    SELECT wbs, tracking_no, process, lot, balance, balance_ok, balance_ng, updated_date, imported_at
                    FROM work_order_details{det_where}
                    ORDER BY updated_date DESC, tracking_no ASC, process ASC, lot ASC
                    LIMIT ? OFFSET ?
                    """,
                    [*det_params, limit, offset],
                ).fetchall()
            ]

            wbs_list = [
                r[0]
                for r in self.conn.execute(
                    "SELECT DISTINCT wbs FROM work_order_summary WHERE wbs != '' "
                    "UNION SELECT DISTINCT wbs FROM work_order_details WHERE wbs != '' ORDER BY 1"
                ).fetchall()
            ]
            process_list = [
                r[0]
                for r in self.conn.execute(
                    "SELECT DISTINCT process FROM work_order_summary WHERE process != '' "
                    "UNION SELECT DISTINCT process FROM work_order_details WHERE process != '' ORDER BY 1"
                ).fetchall()
            ]

        return {
            "summary_rows": sum_rows,
            "summary_total": sum_total,
            "details_rows": det_rows,
            "details_total": det_total,
            "wbs_list": wbs_list,
            "process_list": process_list,
        }

    def summarize(self, wbs: str = "", process: str = "", tracking_no: str = "") -> dict[str, Any]:
        with self._lock:
            sum_where, sum_params = self._build_where(
                wbs=wbs, process=process, tracking_no=tracking_no, is_summary=True
            )
            det_where, det_params = self._build_where(
                wbs=wbs, process=process, tracking_no=tracking_no, is_summary=False
            )

            sum_agg = self.conn.execute(
                f"""
                SELECT
                    COUNT(*) AS row_count,
                    COUNT(DISTINCT tracking_no) AS tracking_count,
                    COUNT(DISTINCT material) AS material_count,
                    COUNT(DISTINCT process) AS process_count,
                    COALESCE(SUM(lots), 0) AS total_lots,
                    COALESCE(SUM(quantity), 0) AS total_quantity,
                    MAX(imported_at) AS last_imported
                FROM work_order_summary{sum_where}
                """,
                sum_params,
            ).fetchone()

            det_agg = self.conn.execute(
                f"""
                SELECT
                    COUNT(*) AS row_count,
                    COUNT(DISTINCT tracking_no) AS tracking_count,
                    COUNT(DISTINCT process) AS process_count,
                    COUNT(DISTINCT lot) AS lot_count,
                    COALESCE(SUM(balance_ok), 0) AS total_balance_ok,
                    COALESCE(SUM(balance_ng), 0) AS total_balance_ng,
                    MAX(imported_at) AS last_imported
                FROM work_order_details{det_where}
                """,
                det_params,
            ).fetchone()

            proc_sum_rows = self.conn.execute(
                f"""
                SELECT
                    process,
                    COUNT(DISTINCT tracking_no) AS tracking_count,
                    COALESCE(SUM(lots), 0) AS lots,
                    COALESCE(SUM(quantity), 0) AS quantity
                FROM work_order_summary{sum_where}
                GROUP BY process
                """,
                sum_params,
            ).fetchall()

            proc_det_rows = self.conn.execute(
                f"""
                SELECT
                    process,
                    COUNT(DISTINCT lot) AS det_lots,
                    COALESCE(SUM(balance_ok), 0) AS balance_ok,
                    COALESCE(SUM(balance_ng), 0) AS balance_ng
                FROM work_order_details{det_where}
                GROUP BY process
                """,
                det_params,
            ).fetchall()

            by_proc_map: dict[str, dict[str, Any]] = {}
            for r in proc_sum_rows:
                by_proc_map[r["process"]] = {
                    "process": r["process"],
                    "tracking_count": r["tracking_count"],
                    "lots": r["lots"],
                    "quantity": r["quantity"],
                    "balance_ok": 0,
                    "balance_ng": 0,
                }
            for r in proc_det_rows:
                entry = by_proc_map.setdefault(
                    r["process"],
                    {
                        "process": r["process"],
                        "tracking_count": 0,
                        "lots": r["det_lots"],
                        "quantity": 0,
                        "balance_ok": 0,
                        "balance_ng": 0,
                    },
                )
                entry["balance_ok"] = r["balance_ok"]
                entry["balance_ng"] = r["balance_ng"]
                if entry["lots"] == 0:
                    entry["lots"] = r["det_lots"]

            total_qty = int(sum_agg["total_quantity"] or 0)
            by_process = sorted(
                by_proc_map.values(),
                key=lambda x: (x["quantity"], x["balance_ok"]),
                reverse=True,
            )
            for p in by_process:
                p["share_pct"] = round((p["quantity"] / total_qty) * 100, 1) if total_qty > 0 else 0.0

            trk_sum_rows = self.conn.execute(
                f"""
                SELECT
                    tracking_no,
                    MAX(wbs) AS wbs,
                    MAX(material) AS material,
                    MAX(material_desc) AS material_desc,
                    COUNT(DISTINCT process) AS process_count,
                    COALESCE(SUM(lots), 0) AS total_lots,
                    COALESCE(SUM(quantity), 0) AS total_quantity,
                    MAX(updated_date) AS updated_date
                FROM work_order_summary{sum_where}
                GROUP BY tracking_no
                ORDER BY total_quantity DESC, tracking_no ASC
                LIMIT 100
                """,
                sum_params,
            ).fetchall()

            det_by_trk = {
                r["tracking_no"]: (r["balance_ok"], r["balance_ng"])
                for r in self.conn.execute(
                    f"""
                    SELECT
                        tracking_no,
                        COALESCE(SUM(balance_ok), 0) AS balance_ok,
                        COALESCE(SUM(balance_ng), 0) AS balance_ng
                    FROM work_order_details{det_where}
                    GROUP BY tracking_no
                    """,
                    det_params,
                ).fetchall()
            }

            by_tracking = []
            for r in trk_sum_rows:
                ok, ng = det_by_trk.get(r["tracking_no"], (0, 0))
                by_tracking.append(
                    {
                        "tracking_no": r["tracking_no"],
                        "wbs": r["wbs"],
                        "material": r["material"],
                        "material_desc": r["material_desc"],
                        "process_count": r["process_count"],
                        "total_lots": r["total_lots"],
                        "total_quantity": r["total_quantity"],
                        "balance_ok": ok,
                        "balance_ng": ng,
                        "updated_date": r["updated_date"],
                    }
                )

        last_updated = sum_agg["last_imported"] or det_agg["last_imported"] or ""
        return {
            "kpi": {
                "total_tracking_nos": max(int(sum_agg["tracking_count"] or 0), int(det_agg["tracking_count"] or 0)),
                "total_materials": int(sum_agg["material_count"] or 0),
                "total_processes": max(int(sum_agg["process_count"] or 0), int(det_agg["process_count"] or 0)),
                "total_lots": int(sum_agg["total_lots"] or 0) or int(det_agg["lot_count"] or 0),
                "total_quantity": total_qty,
                "total_balance_ok": int(det_agg["total_balance_ok"] or 0),
                "total_balance_ng": int(det_agg["total_balance_ng"] or 0),
                "summary_count": int(sum_agg["row_count"] or 0),
                "details_count": int(det_agg["row_count"] or 0),
                "last_updated": last_updated,
            },
            "by_process": by_process,
            "by_tracking": by_tracking,
        }


# --------------------------------------------------------------------
# Mock Data Generator (ตรงกับหน้าจอ http://10.0.210.9/traceability/trace#2)
# --------------------------------------------------------------------

def generate_mock_work_orders(
    wbs: str = "IEE",
    process: str = "",
    tracking_no: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """สร้างข้อมูลจำลอง Work Order Summary & Details สำหรับทดสอบ UI/Export"""
    target_wbs = (wbs or "IEE").strip().upper()
    today = datetime.now().strftime("%Y-%m-%d")

    base_summary = [
        {"wbs": target_wbs, "material": "1611-00027", "material_desc": "01-900437-00-00", "tracking_no": "2701040002", "process": "EOL PRINT", "lots": 1, "quantity": 1076, "updated_date": today},
        {"wbs": target_wbs, "material": "1611-00027", "material_desc": "01-900437-00-00", "tracking_no": "2701040002", "process": "TIGHTNESS TEST", "lots": 2, "quantity": 1322, "updated_date": today},
        {"wbs": target_wbs, "material": "1611-00027", "material_desc": "01-900437-00-00", "tracking_no": "2701040002", "process": "DISPENSING SEALANT", "lots": 2, "quantity": 1325, "updated_date": today},
        {"wbs": target_wbs, "material": "1611-00027", "material_desc": "01-900437-00-00", "tracking_no": "2701040002", "process": "PRESS FIT", "lots": 2, "quantity": 1333, "updated_date": today},
        {"wbs": target_wbs, "material": "1611-00027", "material_desc": "01-900437-00-00", "tracking_no": "2701040002", "process": "CLEANING", "lots": 2, "quantity": 1336, "updated_date": today},
        {"wbs": target_wbs, "material": "1611-00027", "material_desc": "01-900437-00-00", "tracking_no": "2701040002", "process": "CLOSE HOUSING", "lots": 2, "quantity": 1328, "updated_date": today},
        {"wbs": target_wbs, "material": "1611-00027", "material_desc": "01-900437-00-00", "tracking_no": "2701040002", "process": "HEAT STAKING", "lots": 3, "quantity": 1325, "updated_date": today},
        {"wbs": target_wbs, "material": "1611-00027", "material_desc": "01-900437-00-00", "tracking_no": "2701040002", "process": "FINAL", "lots": 25, "quantity": 990, "updated_date": today},
        {"wbs": target_wbs, "material": "1611-00027", "material_desc": "01-900437-00-00", "tracking_no": "2701040002", "process": "EOL TEST", "lots": 1, "quantity": 1079, "updated_date": today},
        {"wbs": target_wbs, "material": "1611-00027", "material_desc": "01-900437-00-00", "tracking_no": "2701040002", "process": "LOAD CARRIER", "lots": 2, "quantity": 1337, "updated_date": today},
        {"wbs": target_wbs, "material": "1611-00028", "material_desc": "01-900438-00-00", "tracking_no": "2701040003", "process": "EOL PRINT", "lots": 2, "quantity": 840, "updated_date": today},
        {"wbs": target_wbs, "material": "1611-00028", "material_desc": "01-900438-00-00", "tracking_no": "2701040003", "process": "EOL TEST", "lots": 2, "quantity": 835, "updated_date": today},
        {"wbs": target_wbs, "material": "1611-00028", "material_desc": "01-900438-00-00", "tracking_no": "2701040003", "process": "FINAL", "lots": 12, "quantity": 820, "updated_date": today},
    ]

    lot_today = datetime.now().strftime("%Y%m%d")
    base_details = [
        {"wbs": target_wbs, "tracking_no": "2701040002", "process": "EOL PRINT", "lot": lot_today, "balance": "1,076 / 0", "balance_ok": 1076, "balance_ng": 0, "updated_date": today},
        {"wbs": target_wbs, "tracking_no": "2701040002", "process": "PRESS FIT", "lot": lot_today, "balance": "996 / 0", "balance_ok": 996, "balance_ng": 0, "updated_date": today},
        {"wbs": target_wbs, "tracking_no": "2701040002", "process": "DISPENSING SEALANT", "lot": lot_today, "balance": "993 / 0", "balance_ok": 993, "balance_ng": 0, "updated_date": today},
        {"wbs": target_wbs, "tracking_no": "2701040002", "process": "TIGHTNESS TEST", "lot": lot_today, "balance": "993 / 0", "balance_ok": 993, "balance_ng": 0, "updated_date": today},
        {"wbs": target_wbs, "tracking_no": "2701040002", "process": "CLEANING", "lot": lot_today, "balance": "999 / 0", "balance_ok": 999, "balance_ng": 0, "updated_date": today},
        {"wbs": target_wbs, "tracking_no": "2701040002", "process": "CLOSE HOUSING", "lot": lot_today, "balance": "993 / 0", "balance_ok": 993, "balance_ng": 0, "updated_date": today},
        {"wbs": target_wbs, "tracking_no": "2701040002", "process": "HEAT STAKING", "lot": lot_today, "balance": "989 / 0", "balance_ok": 989, "balance_ng": 0, "updated_date": today},
        {"wbs": target_wbs, "tracking_no": "2701040002", "process": "FINAL", "lot": "0025", "balance": "33 / 40", "balance_ok": 33, "balance_ng": 40, "updated_date": today},
        {"wbs": target_wbs, "tracking_no": "2701040002", "process": "LOAD CARRIER", "lot": lot_today, "balance": "1,000 / 0", "balance_ok": 1000, "balance_ng": 0, "updated_date": today},
        {"wbs": target_wbs, "tracking_no": "2701040002", "process": "EOL TEST", "lot": lot_today, "balance": "1,079 / 0", "balance_ok": 1079, "balance_ng": 0, "updated_date": today},
        {"wbs": target_wbs, "tracking_no": "2701040003", "process": "EOL PRINT", "lot": lot_today, "balance": "840 / 0", "balance_ok": 840, "balance_ng": 0, "updated_date": today},
        {"wbs": target_wbs, "tracking_no": "2701040003", "process": "EOL TEST", "lot": lot_today, "balance": "835 / 5", "balance_ok": 835, "balance_ng": 5, "updated_date": today},
        {"wbs": target_wbs, "tracking_no": "2701040003", "process": "FINAL", "lot": "0012", "balance": "820 / 0", "balance_ok": 820, "balance_ng": 0, "updated_date": today},
    ]

    proc_filter = process.strip().upper()
    trk_filter = tracking_no.strip()
    if proc_filter:
        base_summary = [r for r in base_summary if r["process"].upper() == proc_filter]
        base_details = [r for r in base_details if r["process"].upper() == proc_filter]
    if trk_filter:
        base_summary = [r for r in base_summary if trk_filter in r["tracking_no"]]
        base_details = [r for r in base_details if trk_filter in r["tracking_no"]]

    return base_summary, base_details


# --------------------------------------------------------------------
# Playwright Automation: /traceability/trace#2 (TRACE WORK ORDER)
# --------------------------------------------------------------------

def fetch_and_export_work_order(
    cfg: dict,
    store: WorkOrderStore,
    export_dir: str | Path,
    wbs: str = "IEE",
    process: str = "",
    tracking_no: str = "",
    creds: tuple[str, str] | None = None,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] = print,
    profile_dir: Path | None = None,
) -> dict[str, Any]:
    """เปิดหน้า /traceability/trace#2, เลือก WBS (เช่น IEE), กด SEARCH, กรอง Process แล้ว EXPORT CSV"""
    from playwright.sync_api import sync_playwright

    target_url = urljoin(cfg.get("trace_url", "http://10.0.210.9"), WORK_ORDER_PATH)
    headless = bool(cfg.get("headless_search", False))
    out_dir = Path(export_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    exported_files: list[str] = []
    summary_imported = 0
    details_imported = 0

    fetcher._check_stop(stop_event)
    with sync_playwright() as pw:
        ctx, extra_browser = fetcher._launch(pw, headless=headless, profile_dir=profile_dir)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            log(f"กำลังเปิดหน้า Work Order: {target_url}")
            page.goto(target_url, timeout=30_000)

            # ถ้าติดหน้า Login
            if "/login" in page.url:
                if creds:
                    log("กำลังเข้าสู่ระบบอัตโนมัติ...")
                    fetcher._submit_login(page, *creds)
                    page.goto(target_url, timeout=30_000)
                elif headless:
                    raise fetcher.Abort("session หมดอายุในโหมดซ่อน Chrome — กรุณาเข้าสู่ระบบใหม่")
                else:
                    log("กรุณาเข้าสู่ระบบในหน้าต่าง Chrome ที่เปิดขึ้นมา...")
                    page.wait_for_url(lambda u: "/login" not in u, timeout=int(cfg.get("login_wait_minutes", 5)) * 60_000)
                    page.goto(target_url, timeout=30_000)

            fetcher._check_stop(stop_event)
            # คลิกแท็บ TRACE WORK ORDER
            tab = page.get_by_role("tab", name=re.compile(r"trace\s*work\s*order", re.I)).or_(
                page.get_by_text(re.compile(r"^\s*trace\s*work\s*order\s*$", re.I))
            ).locator("visible=true").first
            tab.wait_for(timeout=15_000)
            tab.click()

            # เลือก WBS Element (เช่น IEE)
            if wbs.strip():
                log(f"กำลังเลือก WBS Element: {wbs}")
                wbs_ctrl = page.get_by_label(re.compile(r"wbs\s*element", re.I)).locator("visible=true").first
                wbs_ctrl.wait_for(timeout=10_000)
                wbs_ctrl.click()
                opt = page.get_by_role("option", name=re.compile(rf"^\s*{re.escape(wbs.strip())}\s*$", re.I)).first
                opt.wait_for(timeout=10_000)
                opt.click()

            # กรอก Tracking No (ถ้ามี)
            if tracking_no.strip():
                trk_box = page.get_by_label(re.compile(r"tracking\s*no", re.I)).locator("visible=true").first
                if trk_box.count():
                    trk_box.fill(tracking_no.strip())

            # กดปุ่ม SEARCH
            fetcher._check_stop(stop_event)
            log("กำลังกด SEARCH...")
            page.get_by_role("button", name=re.compile(r"^\s*search\s*$", re.I)).locator("visible=true").first.click()
            page.locator(".MuiDataGrid-row").first.wait_for(timeout=20_000)
            # รอให้ loadingOverlay / progressbar หายไป (เหมือน auto_siix.py)
            try:
                page.wait_for_function(
                    "() => !document.querySelector('.MuiDataGrid-loadingOverlay, [role=\"progressbar\"]')",
                    timeout=15_000,
                )
            except Exception:
                pass
            fetcher._sleep_interruptible(0.5, stop_event)

            # กด EXPORT ทั้ง 2 ตาราง (Work Order Summary และ Work Order Details)
            grids = page.locator(".MuiDataGrid-root")
            grid_count = grids.count()
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")

            for idx in range(min(grid_count, 2)):
                fetcher._check_stop(stop_event)
                grid = grids.nth(idx)

                # ถ้ามีการเลือก Process ให้ลองกรองผ่านปุ่ม FILTERS ของ MUI DataGrid ก่อน Export
                if process.strip():
                    try:
                        flt_btn = grid.get_by_role("button", name=re.compile(r"filters?", re.I)).first
                        if flt_btn.count():
                            flt_btn.click()
                            panel = page.locator(".MuiDataGrid-filterForm").locator("visible=true").first
                            panel.wait_for(timeout=3_000)
                            col_sel = panel.locator("select, [role='combobox']").first
                            if col_sel.count():
                                try:
                                    col_sel.select_option(label=re.compile(r"process", re.I))
                                except Exception:
                                    col_sel.click()
                                    page.get_by_role("option", name=re.compile(r"^\s*process\s*$", re.I)).first.click()
                            val_box = panel.locator("input[placeholder*='Filter'], input[type='text']").last
                            if val_box.count():
                                val_box.fill(process.strip())
                            fetcher._sleep_interruptible(0.4, stop_event)
                            page.keyboard.press("Escape")
                    except Exception:
                        pass

                btn = grid.get_by_role("button", name=re.compile(r"^\s*export\s*$", re.I)).first
                if not btn.count():
                    continue
                btn.scroll_into_view_if_needed()
                btn.click()

                # เมนู MUI DataGrid Export -> Download as CSV
                dl_item = page.get_by_role("menuitem", name=re.compile(r"csv", re.I)).or_(
                    page.get_by_text(re.compile(r"download\s+as\s+csv", re.I))
                ).locator("visible=true").first
                dl_item.wait_for(timeout=5_000)

                with page.expect_download(timeout=30_000) as dl_info:
                    dl_item.click()
                download = dl_info.value
                raw_bytes = Path(download.path()).read_bytes()
                kind, parsed_rows = parse_work_order_csv_bytes(raw_bytes, default_wbs=wbs or "IEE")

                # กรอง Process ตามที่เลือกอีกครั้งเพื่อความชัวร์ 100%
                if process.strip():
                    proc_u = process.strip().upper()
                    parsed_rows = [r for r in parsed_rows if r.get("process", "").upper() == proc_u]

                save_path = out_dir / f"work_order_{kind}_{wbs or 'ALL'}_{ts}.csv"
                save_path.write_bytes(raw_bytes)
                exported_files.append(str(save_path))

                if kind == "summary":
                    summary_imported += store.upsert_summary(parsed_rows)
                    log(f"✓ Export Work Order Summary สำเร็จ ({len(parsed_rows)} แถว)")
                else:
                    details_imported += store.upsert_details(parsed_rows)
                    log(f"✓ Export Work Order Details สำเร็จ ({len(parsed_rows)} แถว)")

        finally:
            try:
                ctx.close()
            finally:
                if extra_browser is not None:
                    extra_browser.close()

    return {
        "summary_imported": summary_imported,
        "details_imported": details_imported,
        "exported_files": exported_files,
    }


# --------------------------------------------------------------------
# Export CSV / Excel สำหรับหน้าค้นหา & หน้าสรุป
# --------------------------------------------------------------------

def export_work_orders_csv_text(summary_rows: list[dict[str, Any]], details_rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["[Work Order Summary]"])
    writer.writerow(["WBS", "Material", "Material Description", "Tracking No", "Process", "Lots", "Quantity", "Updated Date"])
    for r in summary_rows:
        writer.writerow([
            r.get("wbs", ""),
            r.get("material", ""),
            r.get("material_desc", ""),
            r.get("tracking_no", ""),
            r.get("process", ""),
            r.get("lots", 0),
            r.get("quantity", 0),
            r.get("updated_date", ""),
        ])
    writer.writerow([])
    writer.writerow(["[Work Order Details]"])
    writer.writerow(["WBS", "Tracking No", "Process", "Lot", "Balance", "Balance OK", "Balance NG", "Updated Date"])
    for r in details_rows:
        writer.writerow([
            r.get("wbs", ""),
            r.get("tracking_no", ""),
            r.get("process", ""),
            r.get("lot", ""),
            r.get("balance", ""),
            r.get("balance_ok", 0),
            r.get("balance_ng", 0),
            r.get("updated_date", ""),
        ])
    return "\ufeff" + buf.getvalue()


def export_work_orders_xlsx(
    summary_data: dict[str, Any],
    summary_rows: list[dict[str, Any]],
    details_rows: list[dict[str, Any]],
    out_path: str | Path,
) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    header_fill = PatternFill("solid", fgColor="0284C7")
    header_font = Font(bold=True, color="FFFFFF")

    # Sheet 1: สรุป
    ws_kpi = wb.active
    ws_kpi.title = "สรุป Work Order"
    kpi = summary_data.get("kpi", {})
    ws_kpi.append(["หัวข้อ", "ค่า"])
    for cell in ws_kpi[1]:
        cell.fill = header_fill
        cell.font = header_font
    ws_kpi.append(["Tracking No ทั้งหมด", kpi.get("total_tracking_nos", 0)])
    ws_kpi.append(["Material ทั้งหมด", kpi.get("total_materials", 0)])
    ws_kpi.append(["Process ทั้งหมด", kpi.get("total_processes", 0)])
    ws_kpi.append(["Lots รวม", kpi.get("total_lots", 0)])
    ws_kpi.append(["Quantity รวม", kpi.get("total_quantity", 0)])
    ws_kpi.append(["Balance OK รวม", kpi.get("total_balance_ok", 0)])
    ws_kpi.append(["Balance NG รวม", kpi.get("total_balance_ng", 0)])

    ws_kpi.append([])
    ws_kpi.append(["Process", "Tracking Count", "Lots", "Quantity", "Balance OK", "Balance NG", "สัดส่วน (%)"])
    row_idx = ws_kpi.max_row
    for cell in ws_kpi[row_idx]:
        cell.fill = header_fill
        cell.font = header_font
    for p in summary_data.get("by_process", []):
        ws_kpi.append([
            p["process"],
            p["tracking_count"],
            p["lots"],
            p["quantity"],
            p["balance_ok"],
            p["balance_ng"],
            p["share_pct"],
        ])

    # Sheet 2: Work Order Summary
    ws_sum = wb.create_sheet("Work Order Summary")
    ws_sum.append(["WBS", "Material", "Material Description", "Tracking No", "Process", "Lots", "Quantity", "Updated Date"])
    for cell in ws_sum[1]:
        cell.fill = header_fill
        cell.font = header_font
    for r in summary_rows:
        ws_sum.append([
            r.get("wbs", ""),
            r.get("material", ""),
            r.get("material_desc", ""),
            r.get("tracking_no", ""),
            r.get("process", ""),
            r.get("lots", 0),
            r.get("quantity", 0),
            r.get("updated_date", ""),
        ])

    # Sheet 3: Work Order Details
    ws_det = wb.create_sheet("Work Order Details")
    ws_det.append(["WBS", "Tracking No", "Process", "Lot", "Balance", "Balance OK", "Balance NG", "Updated Date"])
    for cell in ws_det[1]:
        cell.fill = header_fill
        cell.font = header_font
    for r in details_rows:
        ws_det.append([
            r.get("wbs", ""),
            r.get("tracking_no", ""),
            r.get("process", ""),
            r.get("lot", ""),
            r.get("balance", ""),
            r.get("balance_ok", 0),
            r.get("balance_ng", 0),
            r.get("updated_date", ""),
        ])

    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    wb.save(target)
    return target
