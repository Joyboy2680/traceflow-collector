"""SQLite Database แบบ Thread-safe สำหรับเก็บประวัติการค้นหา ผลลัพธ์ และ History S/N

ปรับปรุงจากเวอร์ชันต้นฉบับ:
- ใช้ threading.RLock และ busy_timeout ป้องกัน database locked ระหว่าง GUI กับ worker thread
- แบ่งชุด query IN (...) ทีละ 500 รายการ เพื่อไม่ให้ชนขีดจำกัดพารามิเตอร์ของ SQLite
- แยกสถานะ 'done' / 'not_found' / 'error' / 'pending' ชัดเจน เพื่อให้ค้นซ้ำตัวไม่พบหรือผิดพลาดได้
- รองรับการค้นซ้ำเฉพาะตัวที่เคย Fail และการสำรองข้อมูล (backup) ก่อนล้างฐานข้อมูล
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

SQL_CHUNK = 500

SCHEMA = """
CREATE TABLE IF NOT EXISTS searches (
    number        TEXT PRIMARY KEY,
    first_seen    TEXT NOT NULL,
    last_searched TEXT,
    status        TEXT NOT NULL DEFAULT 'pending',
    result_count  INTEGER NOT NULL DEFAULT 0,
    note          TEXT
);

CREATE TABLE IF NOT EXISTS results (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    number     TEXT NOT NULL,
    model      TEXT NOT NULL,
    tracking   TEXT NOT NULL,
    process    TEXT NOT NULL,
    result     TEXT,
    extra      TEXT,
    fetched_at TEXT NOT NULL,
    UNIQUE(number, model, tracking, process)
);

CREATE INDEX IF NOT EXISTS idx_results_number ON results(number);
CREATE INDEX IF NOT EXISTS idx_results_model_tracking ON results(model, tracking);

-- History S/N: หนึ่งแถว = serial เข้า process หนึ่งครั้ง (id จากเว็บ)
CREATE TABLE IF NOT EXISTS history (
    id       INTEGER PRIMARY KEY,
    number   TEXT NOT NULL,
    model    TEXT,
    tracking TEXT,
    process  TEXT,
    result   TEXT,
    station  TEXT,
    lot      TEXT,
    at       TEXT,
    symptom  TEXT
);

CREATE INDEX IF NOT EXISTS idx_history_number ON history(number);
CREATE INDEX IF NOT EXISTS idx_history_process ON history(process);

-- เลขที่ค้นด้วย Panel Serial / Serial Assembly -> serial จริงที่เจอ
CREATE TABLE IF NOT EXISTS lookups (
    query  TEXT NOT NULL,
    serial TEXT NOT NULL,
    PRIMARY KEY (query, serial)
);

CREATE INDEX IF NOT EXISTS idx_lookups_serial ON lookups(serial);
"""

MAIN_FIELDS = ("serial", "model", "tracking", "process", "result")


def _now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def _chunks(items: list[str], size: int = SQL_CHUNK) -> Iterable[list[str]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


class Database:
    def __init__(self, folder: str | Path):
        self.path = Path(folder) / "tracking.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, timeout=30.0, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA busy_timeout = 30000")
            try:
                self.conn.execute("PRAGMA journal_mode = WAL")
                self.conn.execute("PRAGMA synchronous = NORMAL")
                self.conn.execute("PRAGMA temp_store = MEMORY")
                self.conn.execute("PRAGMA cache_size = -16000")
            except sqlite3.OperationalError:
                pass
            self.conn.executescript(SCHEMA)
            try:  # รองรับไฟล์ tracking.db เก่าที่ยังไม่มีคอลัมน์ symptom
                self.conn.execute("ALTER TABLE history ADD COLUMN symptom TEXT")
            except sqlite3.OperationalError:
                pass
            self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def backup(self, target_dir: str | Path | None = None) -> Path:
        """สำรองไฟล์ฐานข้อมูลแบบปลอดภัยด้วย SQLite online backup API"""
        out_dir = Path(target_dir) if target_dir else self.path.parent / "Backups"
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = out_dir / f"tracking_backup_{ts}.db"
        with self._lock:
            dst = sqlite3.connect(dest)
            try:
                self.conn.backup(dst)
            finally:
                dst.close()
        return dest

    # ---- จัดการคิวเลขและสถานะ ---------------------------------------

    def known_numbers(self, numbers: Iterable[str]) -> set[str]:
        """คืน set ของเลขที่เคยค้นสำเร็จและมีข้อมูลแล้ว (status='done')"""
        items = list(dict.fromkeys(numbers or []))
        if not items:
            return set()
        found: set[str] = set()
        with self._lock:
            for batch in _chunks(items):
                marks = ",".join("?" * len(batch))
                rows = self.conn.execute(
                    f"SELECT number FROM searches WHERE status='done' AND number IN ({marks})",
                    batch,
                ).fetchall()
                found.update(r["number"] for r in rows)
        return found

    def statuses_for(self, numbers: Iterable[str]) -> dict[str, dict]:
        """คืนสถานะล่าสุดของแต่ละเลขใน searches"""
        items = list(dict.fromkeys(numbers or []))
        if not items:
            return {}
        out: dict[str, dict] = {}
        with self._lock:
            for batch in _chunks(items):
                marks = ",".join("?" * len(batch))
                rows = self.conn.execute(
                    f"SELECT number, status, result_count, note, last_searched "
                    f"FROM searches WHERE number IN ({marks})",
                    batch,
                ).fetchall()
                for r in rows:
                    out[r["number"]] = dict(r)
        return out

    def register(self, numbers: Iterable[str]) -> None:
        """บันทึกเลขเข้าคิว (ถ้ามีอยู่แล้วไม่ทับ)"""
        items = list(dict.fromkeys(numbers or []))
        if not items:
            return
        now = _now()
        with self._lock:
            self.conn.executemany(
                "INSERT OR IGNORE INTO searches (number, first_seen) VALUES (?, ?)",
                [(n, now) for n in items],
            )
            self.conn.commit()

    def mark(self, number: str, status: str, result_count: int = 0, note: str | None = None) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE searches SET last_searched=?, status=?, result_count=?, note=? "
                "WHERE number=?",
                (_now(), status, result_count, note, number),
            )
            self.conn.commit()

    def add_lookup(self, query: str, serials: Iterable[str]) -> None:
        items = list(dict.fromkeys(serials or []))
        if not items:
            return
        with self._lock:
            self.conn.executemany(
                "INSERT OR IGNORE INTO lookups (query, serial) VALUES (?, ?)",
                [(query, s) for s in items],
            )
            self.conn.commit()

    def lookup_map(self, numbers: Iterable[str]) -> dict[str, list[str]]:
        """เลขที่กรอก -> รายการ serial จริงที่ค้นเจอ (คงลำดับเดิม)"""
        items = list(dict.fromkeys(numbers or []))
        if not items:
            return {}
        found: dict[str, list[str]] = {}
        with self._lock:
            for batch in _chunks(items):
                marks = ",".join("?" * len(batch))
                for r in self.conn.execute(
                    f"SELECT query, serial FROM lookups WHERE query IN ({marks})",
                    batch,
                ):
                    found.setdefault(r["query"], []).append(r["serial"])
        return found

    def _serials(self, numbers: Iterable[str]) -> list[str]:
        """ขยายเลขที่ผู้ใช้กรอกเป็น serial จริงทั้งหมด (รวมตัวมันเอง)"""
        items = list(dict.fromkeys(numbers or []))
        if not items:
            return []
        expanded = list(items)
        with self._lock:
            for batch in _chunks(items):
                marks = ",".join("?" * len(batch))
                rows = self.conn.execute(
                    f"SELECT serial FROM lookups WHERE query IN ({marks})",
                    batch,
                ).fetchall()
                expanded.extend(r["serial"] for r in rows)
        return list(dict.fromkeys(expanded))

    def failed_queries(self, numbers: Iterable[str]) -> set[str]:
        """คืน set ของเลขใน input ที่ผลล่าสุด (results) มีสถานะ Fail"""
        items = list(dict.fromkeys(numbers or []))
        if not items:
            return set()
        by_query = self.lookup_map(items)
        all_serials = self._serials(items)
        failed_sns: set[str] = set()
        with self._lock:
            for batch in _chunks(all_serials):
                marks = ",".join("?" * len(batch))
                rows = self.conn.execute(
                    f"SELECT DISTINCT number FROM results "
                    f"WHERE LOWER(COALESCE(result, '')) = 'fail' AND number IN ({marks})",
                    batch,
                ).fetchall()
                failed_sns.update(r["number"] for r in rows)
        out: set[str] = set()
        for q in items:
            mapped = by_query.get(q, [q])
            if q in failed_sns or any(sn in failed_sns for sn in mapped):
                out.add(q)
        return out

    def pending_for(self, numbers: Iterable[str], mode: str = "new") -> list[str]:
        """คำนวณรายการเลขที่ต้องค้นตามโหมดที่เลือก:
        - 'new'  : เลขที่ยังไม่ 'done' (รวม pending / not_found / error)
        - 'fail' : เหมือน 'new' + เลขที่เคย 'done' แต่ผลล่าสุดยังมี Fail
        - 'all'  : ค้นซ้ำใหม่ทั้งหมด
        """
        items = list(dict.fromkeys(numbers or []))
        if not items:
            return []
        if mode == "all":
            return items
        known = self.known_numbers(items)
        if mode == "fail":
            to_recheck = self.failed_queries(items)
            return [n for n in items if n not in known or n in to_recheck]
        return [n for n in items if n not in known]

    def missing_details(self, numbers: Iterable[str]) -> list[dict]:
        """คืนรายละเอียดของเลขใน input ที่ยังไม่มีแถวผลลัพธ์เลย (ไม่พบข้อมูล / ผิดพลาด / ยังไม่ค้น)"""
        items = list(dict.fromkeys(numbers or []))
        if not items:
            return []
        by_query = self.lookup_map(items)
        statuses = self.statuses_for(items)
        existing_sns = {r["number"] for r in self.results_for(items)}
        missing: list[dict] = []
        for q in items:
            mapped = by_query.get(q, [q])
            if q in existing_sns or any(sn in existing_sns for sn in mapped):
                continue
            st = statuses.get(q, {})
            missing.append(
                {
                    "number": q,
                    "status": st.get("status") or "pending",
                    "note": st.get("note") or "",
                    "last_searched": st.get("last_searched") or "",
                }
            )
        return missing

    # ---- ผลลัพธ์และ History ------------------------------------------

    def add_results(self, number: str, records: Iterable[dict]) -> None:
        """บันทึกผล; ถ้าค้นซ้ำแล้ว RESULT เปลี่ยน (เช่น Fail -> Pass หลังซ่อม) จะอัปเดตเป็นค่าล่าสุด"""
        recs = list(records or [])
        if not recs:
            return
        now = _now()
        with self._lock:
            self.conn.executemany(
                "INSERT INTO results (number, model, tracking, process, result, extra, fetched_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(number, model, tracking, process) DO UPDATE SET "
                "result=excluded.result, extra=excluded.extra, fetched_at=excluded.fetched_at",
                [
                    (
                        number,
                        str(r.get("model") or "UNKNOWN"),
                        str(r.get("tracking") or ""),
                        str(r.get("process") or ""),
                        r.get("result"),
                        json.dumps(
                            {k: v for k, v in r.items() if k not in MAIN_FIELDS},
                            ensure_ascii=False,
                        ),
                        now,
                    )
                    for r in recs
                ],
            )
            self.conn.commit()

    def results_for(self, numbers: Iterable[str] | None = None) -> list[dict]:
        """ดึงผลลัพธ์ทั้งหมด หรือเฉพาะเลขที่ระบุ เรียงตาม model > tracking > serial"""
        out: list[dict] = []
        with self._lock:
            if numbers is None:
                rows = self.conn.execute(
                    "SELECT * FROM results ORDER BY model, tracking, number, id"
                ).fetchall()
            else:
                expanded = self._serials(numbers)
                if not expanded:
                    return []
                rows = []
                for batch in _chunks(expanded):
                    marks = ",".join("?" * len(batch))
                    rows.extend(
                        self.conn.execute(
                            f"SELECT * FROM results WHERE number IN ({marks})",
                            batch,
                        ).fetchall()
                    )
                rows.sort(key=lambda r: (r["model"], r["tracking"], r["number"], r["id"]))
            for r in rows:
                item = dict(r)
                item["extra"] = json.loads(item["extra"] or "{}")
                out.append(item)
        return out

    def add_history(self, number: str, rows: Iterable[dict]) -> None:
        """บันทึก History S/N — แถวเดิม (id เดิม) ถูกทับ ไม่เพิ่มซ้ำ"""
        items = list(rows or [])
        if not items:
            return
        with self._lock:
            self.conn.executemany(
                "INSERT OR REPLACE INTO history "
                "(id, number, model, tracking, process, result, station, lot, at, symptom) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        h["id"],
                        number,
                        h.get("model"),
                        h.get("tracking"),
                        h.get("process"),
                        h.get("result"),
                        h.get("station"),
                        h.get("lot"),
                        h.get("at"),
                        h.get("symptom") or "",
                    )
                    for h in items
                ],
            )
            self.conn.commit()

    def save_search_result(
        self,
        query: str,
        records: Iterable[dict],
        history: Iterable[dict],
    ) -> list[str]:
        """บันทึกผลการค้นหา 1 เลขทั้งหมด (results + history + lookups + status) ใน transaction เดียว
        เร็วกว่าและปลอดภัยกว่าบน network share และไม่เกิดข้อมูลครึ่งๆ กลางๆ หากเครื่องดับ
        """
        recs = list(records or [])
        hists = list(history or [])
        serials = list(dict.fromkeys(r["serial"] for r in recs if r.get("serial")))
        now = _now()
        with self._lock:
            self.conn.executemany(
                "INSERT OR IGNORE INTO searches (number, first_seen) VALUES (?, ?)",
                [(n, now) for n in dict.fromkeys([query, *serials])],
            )
            for sn in serials:
                sn_recs = [r for r in recs if r.get("serial") == sn]
                sn_hist = [h for h in hists if h.get("serial") == sn]
                if sn_recs:
                    self.conn.executemany(
                        "INSERT INTO results (number, model, tracking, process, result, extra, fetched_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(number, model, tracking, process) DO UPDATE SET "
                        "result=excluded.result, extra=excluded.extra, fetched_at=excluded.fetched_at",
                        [
                            (
                                sn,
                                str(r.get("model") or "UNKNOWN"),
                                str(r.get("tracking") or ""),
                                str(r.get("process") or ""),
                                r.get("result"),
                                json.dumps(
                                    {k: v for k, v in r.items() if k not in MAIN_FIELDS},
                                    ensure_ascii=False,
                                ),
                                now,
                            )
                            for r in sn_recs
                        ],
                    )
                if sn_hist:
                    self.conn.executemany(
                        "INSERT OR REPLACE INTO history "
                        "(id, number, model, tracking, process, result, station, lot, at, symptom) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [
                            (
                                h["id"],
                                sn,
                                h.get("model"),
                                h.get("tracking"),
                                h.get("process"),
                                h.get("result"),
                                h.get("station"),
                                h.get("lot"),
                                h.get("at"),
                                h.get("symptom") or "",
                            )
                            for h in sn_hist
                        ],
                    )
                if sn != query:
                    self.conn.execute(
                        "UPDATE searches SET last_searched=?, status=?, result_count=?, note=? WHERE number=?",
                        (now, "done", len(sn_recs), None, sn),
                    )
            if serials:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO lookups (query, serial) VALUES (?, ?)",
                    [(query, sn) for sn in serials],
                )
            self.conn.execute(
                "UPDATE searches SET last_searched=?, status=?, result_count=?, note=? WHERE number=?",
                (now, "done", len(recs), None, query),
            )
            self.conn.commit()
        return serials

    def history_for(self, numbers: Iterable[str] | None = None) -> list[dict]:
        """History ทั้งหมด หรือเฉพาะเลขที่ระบุ เรียงตาม serial > เวลา > id"""
        with self._lock:
            if numbers is None:
                rows = self.conn.execute(
                    "SELECT * FROM history ORDER BY number, at, id"
                ).fetchall()
            else:
                expanded = self._serials(numbers)
                if not expanded:
                    return []
                rows = []
                for batch in _chunks(expanded):
                    marks = ",".join("?" * len(batch))
                    rows.extend(
                        self.conn.execute(
                            f"SELECT * FROM history WHERE number IN ({marks})",
                            batch,
                        ).fetchall()
                    )
                rows.sort(key=lambda r: (r["number"], r["at"] or "", r["id"]))
        return [dict(r) for r in rows]

    def processes(self) -> list[str]:
        """รายชื่อ PROCESS ทั้งหมดที่เคยพบใน history"""
        with self._lock:
            return [
                r[0]
                for r in self.conn.execute(
                    "SELECT DISTINCT process FROM history WHERE process <> '' ORDER BY process"
                )
            ]

    def numbers_since(self, days: int) -> list[str]:
        """เลขที่ค้นสำเร็จภายใน N วันล่าสุด"""
        cutoff = (datetime.now() - timedelta(days=days)).isoformat(sep=" ", timespec="seconds")
        with self._lock:
            return [
                r["number"]
                for r in self.conn.execute(
                    "SELECT number FROM searches WHERE status='done' AND last_searched >= ? "
                    "ORDER BY last_searched",
                    (cutoff,),
                )
            ]

    def stats(self) -> dict[str, int]:
        with self._lock:
            q = lambda sql: self.conn.execute(sql).fetchone()[0]
            return {
                "searched": q("SELECT COUNT(*) FROM searches WHERE status='done'"),
                "not_found": q("SELECT COUNT(*) FROM searches WHERE status='not_found'"),
                "errors": q("SELECT COUNT(*) FROM searches WHERE status='error'"),
                "trackings": q("SELECT COUNT(DISTINCT tracking) FROM results"),
                "models": q("SELECT COUNT(DISTINCT model) FROM results"),
            }
