"""TraceFlow Collector — Mobile Web App (PWA) & Factory PC Server

รันบนเครื่อง PC ในวง LAN โรงงานเพื่อให้มือถือ (Android / iPhone) เปิดใช้งานผ่านเบราว์เซอร์
หรือติดตั้งเป็น PWA บนหน้าจอหลัก (Add to Home Screen)

ตัวอย่างการรัน:
    python web_server.py
    python web_server.py --host 0.0.0.0 --port 8000 --data-dir ./mobile_data
"""

from __future__ import annotations

import argparse
import ipaddress
import queue
import socket
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core import APP_NAME, APP_VERSION, auto_siix, config, excel_writer, fetcher, txt_reader, work_order
from core.db import Database

def _resolve_web_dir() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    candidate = base / "web"
    if candidate.is_dir():
        return candidate
    return Path(__file__).resolve().parent / "web"


WEB_DIR = _resolve_web_dir()
MAX_LOGS = 250


def detect_lan_ip() -> str:
    """หา IP ของเครื่องในวง LAN เพื่อแสดงลิงก์สำหรับมือถือ"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def ensure_self_signed_cert(cert_dir: str | Path, lan_ip: str) -> tuple[Path, Path]:
    """สร้างใบรับรอง SSL (Self-signed) สำหรับเปิด HTTPS ในวง LAN เพื่อให้กล้องมือถือทำงานได้"""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError as exc:
        raise RuntimeError(
            "ยังไม่ได้ติดตั้งแพ็กเกจ cryptography สำหรับโหมด --https\n"
            "รัน: python -m pip install --user cryptography"
        ) from exc

    out_dir = Path(cert_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cert_path = out_dir / "cert.pem"
    key_path = out_dir / "key.pem"
    ip_marker = out_dir / "lan_ip.txt"

    if cert_path.exists() and key_path.exists() and ip_marker.exists():
        if ip_marker.read_text(encoding="utf-8").strip() == lan_ip:
            return cert_path, key_path

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, lan_ip),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, APP_NAME),
        ]
    )
    san_entries: list[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ]
    try:
        ip_obj = ipaddress.ip_address(lan_ip)
        if lan_ip != "127.0.0.1":
            san_entries.append(x509.IPAddress(ip_obj))
    except ValueError:
        san_entries.append(x509.DNSName(lan_ip))

    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .sign(key, hashes.SHA256())
    )

    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    ip_marker.write_text(lan_ip, encoding="utf-8")
    return cert_path, key_path


class LoginPayload(BaseModel):
    username: str = ""
    password: str = ""
    mock_mode: bool = False


class ScanPayload(BaseModel):
    value: str


class RealtimeScanPayload(BaseModel):
    value: str
    field: str = "serial"
    save_to_batch: bool = False
    force_live: bool = False
    headless_search: bool = True
    open_web: bool = False


class PastePayload(BaseModel):
    text: str


class SearchStartPayload(BaseModel):
    field: str = "serial"
    research_mode: str = "new"
    headless_search: bool = False


class SettingsPayload(BaseModel):
    mode: str | None = None
    trace_url: str | None = None
    wbs_filter: list[str] | str | None = None
    days_back: int | None = None
    delay_seconds: float | None = None
    timeout_seconds: int | None = None
    max_retries: int | None = None
    login_wait_minutes: int | None = None
    headless_search: bool | None = None
    tray: str | None = None
    tray_sizes: dict[str, int] | str | None = None


class ClearDbPayload(BaseModel):
    backup: bool = True


class AutoTraceRecordPayload(BaseModel):
    judge: str = auto_siix.PROC_FROM_WEB
    tracking: str = ""
    serials: list[str] | None = None
    verify: bool = True


class AutoReworkPayload(BaseModel):
    serials: list[str] | None = None
    error_msg: str = auto_siix.RW_ERROR_MSG
    position: str = ""
    defect: str = auto_siix.RW_DEFECT
    action: str = auto_siix.RW_ACTION


class AutoCancelPayload(BaseModel):
    serials: list[str] | None = None
    start_process: str = auto_siix.PROC_FROM_WEB
    cancel_mode: str = "single"
    try_next: bool = True
    stop_after_one: bool = False


class AutoAnalysisPayload(BaseModel):
    serials: list[str] | None = None


class WorkOrderFetchPayload(BaseModel):
    wbs: str = "IEE"
    process: str = ""
    tracking_no: str = ""


class WorkOrderSyncPayload(BaseModel):
    enabled: bool = False
    interval_minutes: int = 15
    wbs: str = "IEE"
    process: str = ""
    tracking_no: str = ""


def _base_origin(site_cfg: dict | None) -> str:
    url = (site_cfg or {}).get("trace_url") or auto_siix.DEFAULT_BASE_URL
    parts = urlsplit(url)
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return auto_siix.DEFAULT_BASE_URL


def _build_serial_card(
    sn: str,
    recs: list[dict[str, Any]],
    hist: list[dict[str, Any]],
    tray: int | None = None,
    slot: int | None = None,
    is_odd: bool = False,
) -> dict[str, Any]:
    """สร้างโครงสร้างการ์ด Serial สำหรับแอปมือถือ (ใช้ร่วมกันทั้ง /api/results และ /api/scan/realtime)"""
    models = list(dict.fromkeys(r["model"] for r in recs if r.get("model")))
    trackings = list(dict.fromkeys(r["tracking"] for r in recs if r.get("tracking")))
    has_fail = any((r.get("result") or "").lower() == "fail" for r in (hist or recs))
    latest_fail = any((r.get("result") or "").lower() == "fail" for r in recs)

    procs: dict[str, list[dict[str, Any]]] = {}
    for h in hist:
        procs.setdefault(h["process"], []).append(h)
    proc_list = []
    for proc_name, hs in procs.items():
        results_seq, counts, symptoms, stations = excel_writer._entries(hs)
        proc_list.append(
            {
                "process": proc_name,
                "entries": len(hs),
                "pass": counts["pass"],
                "fail": counts["fail"],
                "latest": results_seq[-1],
                "sequence": excel_writer._runs(results_seq),
                "symptom": symptoms or "",
                "station": stations or "",
            }
        )
    if not proc_list and recs:
        for r in recs:
            res_txt = str(r.get("result") or "-")
            low = res_txt.lower()
            proc_list.append(
                {
                    "process": r.get("process") or "-",
                    "entries": 1,
                    "pass": 1 if low == "pass" else 0,
                    "fail": 1 if low == "fail" else 0,
                    "latest": res_txt,
                    "sequence": res_txt,
                    "symptom": "",
                    "station": "",
                }
            )
    return {
        "serial": sn,
        "tray": tray,
        "slot": slot,
        "model": ", ".join(models),
        "tracking": ", ".join(trackings),
        "is_odd": is_odd,
        "ever_failed": has_fail,
        "latest_fail": latest_fail,
        "process_count": len(recs),
        "history_count": len(hist),
        "processes": proc_list,
    }


class _RealtimeSessionWorker:
    """เธรดเฉพาะสำหรับค้นหาแบบเรียลไทม์ (คงเบราว์เซอร์อุ่นไว้ 120 วินาทีเพื่อสแกนต่อเนื่องไวสุด)"""

    IDLE_SECONDS = 120.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._loop, name="TraceFlowRealtimeWorker", daemon=True
                )
                self._thread.start()

    @staticmethod
    def _cfg_key(site_cfg: dict[str, Any], creds: tuple[str, str] | None) -> tuple:
        return (
            site_cfg.get("mode"),
            site_cfg.get("trace_url"),
            bool(site_cfg.get("headless_search")),
            tuple(site_cfg.get("wbs_filter") or []),
            site_cfg.get("days_back"),
            creds,
        )

    def _loop(self) -> None:
        ctx = None
        search_fn = None
        active_key = None

        def _close_session() -> None:
            nonlocal ctx, search_fn, active_key
            if ctx is not None:
                try:
                    ctx.__exit__(None, None, None)
                except Exception:
                    pass
            ctx = None
            search_fn = None
            active_key = None

        try:
            while True:
                try:
                    cmd, payload, reply_q = self._tasks.get(timeout=self.IDLE_SECONDS)
                except queue.Empty:
                    _close_session()
                    continue

                if cmd == "shutdown":
                    _close_session()
                    if reply_q is not None:
                        reply_q.put(("ok", None))
                    return

                if cmd == "reset":
                    _close_session()
                    if reply_q is not None:
                        reply_q.put(("ok", None))
                    continue

                if cmd == "search":
                    value, field, site_cfg, creds, log_cb = payload
                    want_key = self._cfg_key(site_cfg, creds)
                    try:
                        if search_fn is None or active_key != want_key:
                            _close_session()
                            ctx = fetcher.open_session(
                                site_cfg,
                                log_cb,
                                creds,
                                profile_dir=config.local_browser_profile_dir("browser_profile_realtime"),
                            )
                            search_fn = ctx.__enter__()
                            active_key = want_key
                        result = search_fn(value, field)
                        reply_q.put(("ok", result))
                    except Exception as exc:
                        # ปิด session ที่เสียเพื่อให้การสแกนครั้งถัดไปเปิดใหม่ได้สะอาด
                        _close_session()
                        reply_q.put(("err", exc))
        finally:
            _close_session()

    def search(
        self,
        value: str,
        field: str,
        site_cfg: dict[str, Any],
        creds: tuple[str, str] | None,
        log_cb,
        timeout: float = 90.0,
    ):
        self._ensure_thread()
        reply_q: queue.Queue = queue.Queue(maxsize=1)
        self._tasks.put(("search", (value, field, site_cfg, creds, log_cb), reply_q))
        status, data = reply_q.get(timeout=timeout)
        if status == "err":
            raise data
        return data

    def reset(self) -> None:
        with self._lock:
            alive = self._thread is not None and self._thread.is_alive()
        if alive:
            self._tasks.put(("reset", None, None))

    def shutdown(self) -> None:
        with self._lock:
            t = self._thread
        if t is not None and t.is_alive():
            reply_q: queue.Queue = queue.Queue(maxsize=1)
            self._tasks.put(("shutdown", None, reply_q))
            try:
                reply_q.get(timeout=3.0)
            except queue.Empty:
                pass
            t.join(timeout=2.0)


class ServerState:
    """สถานะรวมของฝั่ง Server (Thread-safe สำหรับการเรียกจากมือถือหลายเครื่องพร้อมกัน)"""

    def __init__(self, data_dir: Path, settings_path: Path | None = None):
        self.lock = threading.RLock()
        self.settings_path = settings_path or (data_dir / "mobile_settings.json")
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self.cfg = config.load(self.settings_path)
        self.cfg["out_folder"] = str(self.data_dir)
        self.db = Database(self.data_dir)
        self.site_cfg, _ = fetcher.load_config(self.data_dir)
        excel_writer.tidy(self.data_dir)

        self.creds: tuple[str, str] | None = None  # เก็บใน RAM เท่านั้น ไม่บันทึกลงไฟล์
        self.logged_in_user: str | None = None

        self.batch_numbers: list[str] = []
        self.batch_source: str = ""
        self.scan_file: Path | None = None

        self.worker: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.job: dict[str, Any] = {
            "running": False,
            "cancelled": False,
            "field": "serial",
            "total": 0,
            "done": 0,
            "ok": 0,
            "not_found": 0,
            "failed": 0,
            "rows": 0,
            "message": "พร้อมใช้งาน",
            "started_at": None,
            "finished_at": None,
            "logs": [],
        }

        # สถานะ Auto SIIX (4 โหมด)
        self.auto_flags = auto_siix.AutoStopFlags()
        self.auto_worker: threading.Thread | None = None
        self.auto_job: dict[str, Any] = {
            "running": False,
            "mode": "",
            "done": 0,
            "total": 0,
            "message": "พร้อมใช้งาน",
            "started_at": None,
            "finished_at": None,
            "logs": [],
            "last_files": [],
        }

        # Work Order Store & Fetch Job (/traceability/trace#2)
        self.wo_store = work_order.WorkOrderStore(self.data_dir)
        self.wo_worker: threading.Thread | None = None
        self.wo_stop_event = threading.Event()
        self.wo_job: dict[str, Any] = {
            "running": False,
            "wbs": "IEE",
            "process": "",
            "message": "พร้อมใช้งาน",
            "summary_imported": 0,
            "details_imported": 0,
            "exported_files": [],
            "logs": [],
            "started_at": None,
            "finished_at": None,
        }
        self.wo_sync: dict[str, Any] = {
            "enabled": False,
            "interval_minutes": 15,
            "wbs": "IEE",
            "process": "",
            "tracking_no": "",
            "last_run_at": None,
            "next_run_at": None,
            "last_status": "ปิดใช้งาน",
        }
        self._wo_sync_stop = threading.Event()
        self._wo_sync_thread: threading.Thread | None = None

        # แคชในหน่วยความจำเพื่อป้องกันเซิร์ฟเวอร์กระตุกระหว่าง Poll / สแกนเร็ว
        self._lan_ip: str = detect_lan_ip()
        self._cache_version: int = 0
        self._cached_db_snapshot: tuple[
            int, list[dict[str, Any]], list[str], dict[str, Any], dict[str, Any]
        ] | None = None
        self._auto_files_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._realtime_lock = threading.Lock()
        self._realtime_worker = _RealtimeSessionWorker()

    def invalidate_cache(self) -> None:
        with self.lock:
            self._cache_version += 1
            self._cached_db_snapshot = None

    def invalidate_auto_files(self) -> None:
        with self.lock:
            self._auto_files_cache = None

    def close(self) -> None:
        self.stop_event.set()
        self.wo_stop_event.set()
        self.auto_flags.request_emergency()
        self._realtime_worker.shutdown()
        with self.lock:
            self.db.close()
            self.wo_store.close()

    def sync_credentials(self, username: str | None, password: str | None) -> None:
        """ซิงก์บัญชีผู้ใช้จากหน้าจอ Desktop มายัง Mobile Server ใน RAM"""
        with self.lock:
            if username and password:
                self.creds = (username, password)
                self.logged_in_user = username
                self.cfg["username"] = username
                if self.site_cfg.get("mode") != "browser":
                    self.site_cfg["mode"] = "browser"
                    fetcher.save_config(self.data_dir, self.site_cfg)
                self.invalidate_cache()
            else:
                self.creds = None
                self.logged_in_user = None
                self.invalidate_cache()
        self._realtime_worker.reset()
        if username and password:
            self.add_log(f"ซิงก์บัญชีจากเครื่อง PC แล้ว: {username}", "ok")

    def realtime_lookup(
        self,
        value: str,
        *,
        field: str = "serial",
        save_to_batch: bool = False,
        force_live: bool = False,
        headless_search: bool = True,
        open_web: bool = False,
    ) -> dict[str, Any]:
        """สแกนและค้นหาแบบเรียลไทม์ (เช็ค DB ก่อนเพื่อความเร็ว หรือดึงเว็บสดด้วย Warm Session)"""
        clean_val = value.strip()
        if not clean_val:
            raise HTTPException(status_code=400, detail="ค่าที่สแกนว่างเปล่า")
        if field not in fetcher.FIELDS:
            field = "serial"
        if open_web:
            force_live = True
            headless_search = False

        t0 = time.monotonic()

        # บันทึกเข้าชุดสแกนด้วยถ้าผู้ใช้เปิดโหมด "เก็บลงชุดไปด้วย"
        saved_to_batch = False
        already_in_batch = False
        tray_info: tuple[int | None, int | None] = (None, None)
        batch_count = 0
        if save_to_batch:
            with self.lock:
                if clean_val in self.batch_numbers:
                    already_in_batch = True
                    pos = self.batch_numbers.index(clean_val)
                    tray_info = excel_writer.slot(pos, self.tray_size())
                    batch_count = len(self.batch_numbers)
                else:
                    if self.scan_file is None:
                        now = datetime.now()
                        self.scan_file = (
                            self.data_dir / "Scan" / f"{now:%m-%d-%y}" / f"MobileScan_{now:%Y%m%d_%H%M%S}.txt"
                        )
                        self.scan_file.parent.mkdir(parents=True, exist_ok=True)
                        self.batch_source = self.scan_file.name
                    with self.scan_file.open("a", encoding="utf-8") as f:
                        f.write(clean_val + "\n")
                    self.batch_numbers.append(clean_val)
                    self.db.register([clean_val])
                    idx = len(self.batch_numbers)
                    tray_info = excel_writer.slot(idx - 1, self.tray_size())
                    batch_count = idx
                    saved_to_batch = True
                    self.invalidate_cache()
        else:
            with self.lock:
                batch_count = len(self.batch_numbers)
                if clean_val in self.batch_numbers:
                    already_in_batch = True
                    pos = self.batch_numbers.index(clean_val)
                    tray_info = excel_writer.slot(pos, self.tray_size())

        # 1) Fast Path: เช็คจากฐานข้อมูลก่อน (ถ้าไม่ได้สั่ง force_live)
        source = "cache"
        records: list[dict[str, Any]] = []
        history: list[dict[str, Any]] = []
        note = ""

        if not force_live:
            cached_recs = self.db.results_for([clean_val])
            if cached_recs:
                records = cached_recs
                history = self.db.history_for([clean_val])

        # 2) Live Fetch Path: ยังไม่มีใน DB หรือผู้ใช้เลือก "ดึงเว็บสดทุกครั้ง"
        if not records:
            with self.lock:
                if self.job.get("running"):
                    raise HTTPException(
                        status_code=409,
                        detail="ระบบกำลังค้นหาชุดงานอยู่ กรุณารอสักครู่หรือหยุดงานค้นหาก่อน",
                    )
                site_cfg = dict(self.site_cfg)
                site_cfg["headless_search"] = bool(headless_search)
                creds = self.creds
                mode = site_cfg.get("mode", "browser")

            with self._realtime_lock:
                try:
                    live_recs, skipped, live_hist = self._realtime_worker.search(
                        clean_val,
                        field,
                        site_cfg,
                        creds,
                        lambda msg: self.add_log(f"[สด] {msg}", "info"),
                    )
                except Exception as exc:
                    err_msg = str(exc).splitlines()[0][:240]
                    self.add_log(f"[สด] {clean_val} → ผิดพลาด: {err_msg}", "err")
                    raise HTTPException(status_code=502, detail=f"ค้นหาสดไม่สำเร็จ: {err_msg}") from None

            source = "mock" if mode == "mock" else "live"
            self.db.register([clean_val])
            if live_recs:
                self.db.save_search_result(clean_val, live_recs, live_hist)
                self.invalidate_cache()
                records = self.db.results_for([clean_val])
                history = self.db.history_for([clean_val])
                self.add_log(
                    f"[สด] {clean_val} → พบ {len(records)} process ({source})",
                    "ok",
                )
            else:
                note = (
                    f"ข้ามทั้งหมดเพราะ WBS ({', '.join(sorted(set(skipped)))})"
                    if skipped
                    else "ไม่พบข้อมูลในระบบในช่วงวันที่ที่กำหนด"
                )
                self.db.mark(clean_val, "not_found", 0, note)
                self.invalidate_cache()
                self.add_log(f"[สด] {clean_val} → ไม่พบข้อมูล ({note})", "warn")

        elapsed_ms = int((time.monotonic() - t0) * 1000)

        # จัดกลุ่มผลลัพธ์เป็นการ์ดสำหรับแสดงผลทันทีบนมือถือ
        by_sn_rec: dict[str, list[dict[str, Any]]] = {}
        for r in records:
            by_sn_rec.setdefault(r["number"], []).append(r)
        by_sn_hist: dict[str, list[dict[str, Any]]] = {}
        for h in history:
            by_sn_hist.setdefault(h["number"], []).append(h)

        cards = [
            _build_serial_card(
                sn,
                recs,
                by_sn_hist.get(sn, []),
                tray=tray_info[0],
                slot=tray_info[1],
            )
            for sn, recs in by_sn_rec.items()
        ]

        trace_url = self.site_cfg.get("trace_url", "")
        if not cards:
            return {
                "ok": True,
                "value": clean_val,
                "field": field,
                "source": source,
                "found": False,
                "verdict": "NOT_FOUND",
                "model": "",
                "tracking": "",
                "latest_process": "",
                "latest_result": "",
                "process_count": 0,
                "fail_count": 0,
                "ever_failed": False,
                "note": note or "ไม่พบข้อมูลในระบบ",
                "trace_url": trace_url,
                "web_opened": bool(open_web and source == "live"),
                "elapsed_ms": elapsed_ms,
                "saved_to_batch": saved_to_batch,
                "already_in_batch": already_in_batch,
                "tray": tray_info[0],
                "slot": tray_info[1],
                "batch_count": batch_count,
                "item": None,
                "items": [],
            }

        primary = cards[0]
        all_procs = [p for c in cards for p in c["processes"]]
        fail_events = sum(int(p.get("fail") or 0) for p in all_procs)
        any_latest_fail = any(c["latest_fail"] for c in cards)
        any_ever_fail = any(c["ever_failed"] for c in cards)
        verdict = "FAIL" if any_latest_fail else "PASS"
        latest_proc = all_procs[-1]["process"] if all_procs else ""
        latest_res = all_procs[-1]["latest"] if all_procs else verdict

        models = list(dict.fromkeys(c["model"] for c in cards if c.get("model")))
        trackings = list(dict.fromkeys(c["tracking"] for c in cards if c.get("tracking")))

        return {
            "ok": True,
            "value": clean_val,
            "field": field,
            "source": source,
            "found": True,
            "verdict": verdict,
            "model": ", ".join(models),
            "tracking": ", ".join(trackings),
            "latest_process": latest_proc,
            "latest_result": latest_res,
            "process_count": sum(int(c["process_count"]) for c in cards),
            "fail_count": fail_events,
            "ever_failed": any_ever_fail,
            "note": note,
            "trace_url": trace_url,
            "web_opened": bool(open_web and source == "live"),
            "elapsed_ms": elapsed_ms,
            "saved_to_batch": saved_to_batch,
            "already_in_batch": already_in_batch,
            "tray": tray_info[0],
            "slot": tray_info[1],
            "batch_count": batch_count,
            "item": primary,
            "items": cards,
        }

    def add_log(self, message: str, level: str = "info") -> None:
        entry = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "message": message,
        }
        with self.lock:
            self.job["logs"].append(entry)
            if len(self.job["logs"]) > MAX_LOGS:
                self.job["logs"] = self.job["logs"][-MAX_LOGS:]

    def tray_size(self) -> int:
        sizes = config.normalize_tray_sizes(self.cfg.get("tray_sizes"))
        return sizes.get(self.cfg.get("tray", "PCB"), 24)

    def build_trays(self, numbers: list[str] | None) -> dict[str, tuple[int, int]]:
        if not numbers:
            return {}
        by_query = self.db.lookup_map(numbers)
        size = self.tray_size()
        trays: dict[str, tuple[int, int]] = {}
        for i, n in enumerate(numbers):
            pos = excel_writer.slot(i, size)
            trays.setdefault(n, pos)
            for sn in by_query.get(n, [n]):
                trays.setdefault(sn, pos)
        return trays

    def batch_items(self) -> list[dict[str, Any]]:
        with self.lock:
            nums = list(self.batch_numbers)
            size = self.tray_size()
        if not nums:
            return []
        statuses = self.db.statuses_for(nums)
        failed_set = self.db.failed_queries(nums)
        items = []
        for idx, n in enumerate(nums, start=1):
            tray, at = excel_writer.slot(idx - 1, size)
            st = (statuses.get(n) or {}).get("status", "pending")
            if n in failed_set:
                badge = "fail"
            elif st == "done":
                badge = "done"
            elif st == "not_found":
                badge = "not_found"
            elif st == "error":
                badge = "error"
            else:
                badge = "new"
            items.append(
                {
                    "index": idx,
                    "number": n,
                    "tray": tray,
                    "slot": at,
                    "status": badge,
                    "note": (statuses.get(n) or {}).get("note") or "",
                }
            )
        return items

    def kpis(self) -> dict[str, Any]:
        with self.lock:
            nums = list(self.batch_numbers)
        if nums:
            records = self.db.results_for(nums)
            history = self.db.history_for(nums)
            missing = self.db.missing_details(nums)
            trays = self.build_trays(nums)
        else:
            records = self.db.results_for(None)
            history = self.db.history_for(None)
            missing = []
            trays = {}
        data = excel_writer.compute_kpis(records, history, missing=missing, trays=trays)
        data["batch_count"] = len(nums)
        return data

    def _get_cached_db_parts(
        self,
    ) -> tuple[list[dict[str, Any]], list[str], dict[str, Any], dict[str, Any]]:
        with self.lock:
            ver = self._cache_version
            cached = self._cached_db_snapshot
            if cached is not None and cached[0] == ver:
                return cached[1], cached[2], cached[3], cached[4]
        items = self.batch_items()
        procs = self.db.processes()
        stats = self.db.stats()
        kpis = self.kpis()
        with self.lock:
            if self._cache_version == ver:
                self._cached_db_snapshot = (ver, items, procs, stats, kpis)
        return items, procs, stats, kpis

    def snapshot(self) -> dict[str, Any]:
        items, procs, stats, kpis = self._get_cached_db_parts()
        with self.lock:
            n = len(self.batch_numbers)
            size = self.tray_size()
            next_tray, next_slot = excel_writer.slot(n, size)
            job_copy = dict(self.job)
            job_copy["logs"] = list(self.job["logs"][-80:])
            return {
                "app": {"name": APP_NAME, "version": APP_VERSION, "lan_ip": self._lan_ip},
                "auth": {
                    "logged_in": self.logged_in_user is not None,
                    "username": self.logged_in_user or self.cfg.get("username") or "",
                    "mode": self.site_cfg.get("mode", "browser"),
                },
                "settings": {
                    **self.site_cfg,
                    "tray": self.cfg.get("tray", "PCB"),
                    "tray_sizes": config.normalize_tray_sizes(self.cfg.get("tray_sizes")),
                    "research_mode": self.cfg.get("research_mode", "new"),
                    "search_field": self.cfg.get("search_field", "serial"),
                },
                "batch": {
                    "source": self.batch_source,
                    "count": n,
                    "next_tray": next_tray,
                    "next_slot": next_slot,
                    "items": items,
                },
                "processes": procs,
                "db_stats": stats,
                "kpis": kpis,
                "job": job_copy,
                "auto_running": bool(self.auto_job["running"]),
            }

    # ---- Auto SIIX (4 โหมด) ฝั่ง Server ------------------------------

    def auto_log_dir(self) -> Path:
        p = self.data_dir / "log"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def auto_add_log(self, message: str) -> None:
        lvl = "info"
        if any(k in message for k in ("✗", "✘", "‼")):
            lvl = "err"
        elif any(k in message for k in ("⏱", "⚠")):
            lvl = "warn"
        elif "✓" in message or "💾" in message:
            lvl = "ok"
        entry = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "level": lvl,
            "message": message,
        }
        with self.lock:
            self.auto_job["logs"].append(entry)
            if len(self.auto_job["logs"]) > MAX_LOGS:
                self.auto_job["logs"] = self.auto_job["logs"][-MAX_LOGS:]

    def auto_list_files(self) -> list[dict[str, Any]]:
        now_m = time.monotonic()
        with self.lock:
            cached = self._auto_files_cache
            if cached is not None and (now_m - cached[0]) < 1.5:
                return cached[1]
        log_dir = self.data_dir / "log"
        if not log_dir.is_dir():
            return []
        files = []
        for p in log_dir.iterdir():
            if not p.is_file():
                continue
            if p.suffix.lower() not in (".csv", ".xlsx", ".txt"):
                continue
            st = p.stat()
            files.append(
                {
                    "name": p.name,
                    "size": st.st_size,
                    "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    "_ts": st.st_mtime,
                }
            )
        files.sort(key=lambda x: x["_ts"], reverse=True)
        result = [{k: v for k, v in f.items() if k != "_ts"} for f in files[:25]]
        with self.lock:
            self._auto_files_cache = (now_m, result)
        return result

    def auto_snapshot(self) -> dict[str, Any]:
        with self.lock:
            job_copy = dict(self.auto_job)
            job_copy["logs"] = list(self.auto_job["logs"][-100:])
            batch_count = len(self.batch_numbers)
        return {
            "job": job_copy,
            "batch_count": batch_count,
            "proc_from_web": auto_siix.PROC_FROM_WEB,
            "default_processes": list(auto_siix.DEFAULT_PROCESSES),
            "defect_options": list(auto_siix.RW_DEFECT_OPTIONS),
            "action_options": list(auto_siix.RW_ACTION_OPTIONS),
            "default_error_msg": auto_siix.RW_ERROR_MSG,
            "default_defect": auto_siix.RW_DEFECT,
            "default_action": auto_siix.RW_ACTION,
            "files": self.auto_list_files(),
        }

    def resolve_auto_serials(self, provided: list[str] | None) -> list[str]:
        if provided is not None and len(provided) > 0:
            raw = [str(s).strip() for s in provided if str(s).strip()]
        else:
            with self.lock:
                raw = list(self.batch_numbers)
        return list(dict.fromkeys(raw))

    def start_auto_job(self, mode: str, total: int, runner_fn) -> dict[str, Any]:
        with self.lock:
            if self.auto_worker and self.auto_worker.is_alive():
                raise HTTPException(status_code=409, detail="Auto SIIX กำลังทำงานอยู่ กรุณารอให้เสร็จหรือกดหยุดก่อน")
            self.auto_flags.reset()
            self.auto_job.update(
                running=True,
                mode=mode,
                done=0,
                total=total,
                message=f"กำลังเริ่มโหมด {mode} ({total} รายการ)...",
                started_at=datetime.now().strftime("%H:%M:%S"),
                finished_at=None,
                last_files=[],
            )
            site_cfg = dict(self.site_cfg)
            creds = self.creds
            headless = bool(site_cfg.get("headless_search", False))

        def _work() -> None:
            log_dir = self.auto_log_dir()
            web = None
            produced: list[str] = []

            def prog_cb(done: int, tot: int, txt: str) -> None:
                with self.lock:
                    self.auto_job.update(done=done, total=tot, message=txt)

            try:
                if site_cfg.get("mode") == "mock":
                    self.auto_add_log("เริ่ม Auto SIIX ในโหมดทดสอบ (Mock)")
                    web = auto_siix.MockAutoSiixWeb(log=self.auto_add_log, flags=self.auto_flags)
                else:
                    web = auto_siix.AutoSiixWeb(
                        base_url=_base_origin(site_cfg),
                        log=self.auto_add_log,
                        log_dir=log_dir,
                        flags=self.auto_flags,
                        creds=creds,
                        headless=headless,
                    )
                res = runner_fn(web, self.auto_add_log, prog_cb, log_dir, self.auto_flags)
                if isinstance(res, dict):
                    for key in ("files", "verify_files"):
                        val = res.get(key)
                        if isinstance(val, dict):
                            for path_str in val.values():
                                if path_str:
                                    produced.append(Path(path_str).name)
                    if res.get("csv"):
                        produced.append(Path(res["csv"]).name)
                summary = f"เสร็จสิ้นโหมด {mode}"
                if isinstance(res, dict) and "ok" in res and "total" in res:
                    summary = f"{mode}: ผ่าน {res['ok']}/{res['total']}"
                with self.lock:
                    self._auto_files_cache = None
                    self.auto_job.update(
                        running=False,
                        message=summary,
                        finished_at=datetime.now().strftime("%H:%M:%S"),
                        last_files=list(dict.fromkeys(produced)),
                    )
            except Exception as exc:
                self.auto_add_log(f"✗ ผิดพลาด: {exc}")
                with self.lock:
                    self._auto_files_cache = None
                    self.auto_job.update(
                        running=False,
                        message=f"ผิดพลาด: {exc}",
                        finished_at=datetime.now().strftime("%H:%M:%S"),
                    )
            finally:
                if web is not None:
                    try:
                        web.close()
                    except Exception:
                        pass
                # บันทึก run_log_*.txt ลงโฟลเดอร์ log อัตโนมัติเหมือน AutoSIIXTool v40
                try:
                    with self.lock:
                        lines = [f"[{e['time']}] {e['message']}" for e in self.auto_job["logs"]]
                    if lines:
                        p = auto_siix.out_path(log_dir, f"run_log_{datetime.now():%Y%m%d_%H%M%S}.txt")
                        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
                except Exception:
                    pass
                self.invalidate_auto_files()

        with self.lock:
            self.auto_worker = threading.Thread(target=_work, daemon=True)
            self.auto_worker.start()
        return {"started": True, "mode": mode, "total": total}

    def start_search(self, field: str, research_mode: str, headless_search: bool) -> dict[str, Any]:
        if field not in fetcher.FIELDS:
            raise HTTPException(status_code=400, detail=f"ไม่รู้จักช่องค้นหา '{field}'")
        if research_mode not in ("new", "fail", "all"):
            raise HTTPException(status_code=400, detail="research_mode ต้องเป็น new, fail หรือ all")

        self._realtime_worker.reset()

        with self.lock:
            if self.worker and self.worker.is_alive():
                raise HTTPException(status_code=409, detail="กำลังค้นหาอยู่ กรุณารอให้เสร็จหรือกดหยุดก่อน")
            if not self.batch_numbers:
                raise HTTPException(status_code=400, detail="ยังไม่มีเลข Serial ในชุด — สแกน วางเลข หรืออัปโหลด .txt ก่อน")
            nums = list(self.batch_numbers)
            self.cfg["search_field"] = field
            self.cfg["research_mode"] = research_mode
            self.cfg["headless_search"] = headless_search
            config.save(self.cfg, self.settings_path)

            self.db.register(nums)
            pending = self.db.pending_for(nums, mode=research_mode)
            if not pending:
                self.job.update(
                    running=False,
                    cancelled=False,
                    field=field,
                    total=0,
                    done=0,
                    ok=0,
                    not_found=0,
                    failed=0,
                    rows=0,
                    message="ทุกเลขในชุดมีข้อมูลในฐานข้อมูลครบแล้ว พร้อมส่งออกรายงานทันที",
                    finished_at=datetime.now().strftime("%H:%M:%S"),
                )
                self.add_log("ทุกเลขมีข้อมูลครบแล้ว — ไม่ต้องค้นซ้ำ", "ok")
                return {"started": False, "pending": 0, "message": self.job["message"]}

            self.stop_event.clear()
            self.job.update(
                running=True,
                cancelled=False,
                field=field,
                total=len(pending),
                done=0,
                ok=0,
                not_found=0,
                failed=0,
                rows=0,
                message=f"กำลังเริ่มต้นค้นหา {len(pending)} รายการ...",
                started_at=datetime.now().strftime("%H:%M:%S"),
                finished_at=None,
            )
            site_cfg = dict(self.site_cfg)
            site_cfg["headless_search"] = headless_search
            creds = self.creds

            self.worker = threading.Thread(
                target=self._run_worker,
                args=(pending, field, site_cfg, creds),
                daemon=True,
            )
            self.worker.start()
            return {"started": True, "pending": len(pending), "message": self.job["message"]}

    def _run_worker(
        self,
        pending: list[str],
        field: str,
        site_cfg: dict[str, Any],
        creds: tuple[str, str] | None,
    ) -> None:
        total = len(pending)
        if site_cfg.get("mode") == "mock":
            self.add_log("เริ่มค้นหาในโหมดทดสอบ (Mock)", "warn")
        else:
            mode_txt = "Headless" if site_cfg.get("headless_search") else "เปิดหน้าต่าง"
            self.add_log(f"กำลังเปิด Google Chrome บน PC ({mode_txt})...", "info")

        ok = not_found = failed = rows = 0
        cancelled = False
        try:
            with fetcher.open_session(
                site_cfg,
                lambda msg: self.add_log(msg, "info"),
                creds,
                stop_event=self.stop_event,
            ) as search:
                for i, number in enumerate(pending, start=1):
                    if self.stop_event.is_set():
                        cancelled = True
                        break
                    try:
                        records, skipped, history = search(number, field)
                        if records:
                            serials = self.db.save_search_result(number, records, history)
                            ok += 1
                            rows += len(records)
                            t_cnt = len({r["tracking"] for r in records})
                            extra = f"{len(serials)} serial · " if field != "serial" else ""
                            self.add_log(
                                f"[{i}/{total}] {number} → {extra}{t_cnt} tracking · {len(records)} process",
                                "ok",
                            )
                        else:
                            not_found += 1
                            note = (
                                f"ข้ามทั้งหมดเพราะ WBS ({', '.join(sorted(set(skipped)))})"
                                if skipped
                                else "ไม่พบข้อมูลในระบบในช่วงวันที่ที่กำหนด"
                            )
                            self.db.mark(number, "not_found", 0, note)
                            self.add_log(f"[{i}/{total}] {number} → ไม่พบข้อมูล ({note})", "warn")
                    except fetcher.Cancelled:
                        cancelled = True
                        break
                    except fetcher.Abort:
                        raise
                    except Exception as exc:
                        failed += 1
                        self.db.mark(number, "error", 0, str(exc))
                        self.add_log(f"[{i}/{total}] {number} → ผิดพลาด: {exc}", "err")

                    with self.lock:
                        self.job.update(
                            done=i,
                            ok=ok,
                            not_found=not_found,
                            failed=failed,
                            rows=rows,
                            message=f"ทำไปแล้ว {i}/{total} ตัว (สำเร็จ {ok} · ไม่พบ {not_found} · พลาด {failed})",
                        )
        except fetcher.Cancelled:
            cancelled = True
        except Exception as exc:
            self.add_log(f"หยุดค้นหา: {exc}", "err")

        prefix = "หยุดค้นหากลางคัน" if cancelled else "ค้นหาเสร็จสิ้น"
        summary = f"{prefix}: สำเร็จ {ok} · ไม่พบ {not_found} · ผิดพลาด {failed} · ได้ {rows} process"
        self.add_log(summary, "warn" if cancelled else "ok")
        with self.lock:
            self.job.update(
                running=False,
                cancelled=cancelled,
                ok=ok,
                not_found=not_found,
                failed=failed,
                rows=rows,
                message=summary,
                finished_at=datetime.now().strftime("%H:%M:%S"),
            )
        self.invalidate_cache()

    # ---- Work Order (/traceability/trace#2) ---------------------------

    def wo_add_log(self, text: str, level: str = "info") -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        with self.lock:
            logs = self.wo_job["logs"]
            logs.append({"ts": ts, "level": level, "text": text})
            if len(logs) > MAX_LOGS:
                del logs[: len(logs) - MAX_LOGS]

    def work_order_status(self) -> dict[str, Any]:
        with self.lock:
            return dict(self.wo_job, logs=list(self.wo_job["logs"]))

    def start_work_order_fetch(self, wbs: str = "IEE", process: str = "", tracking_no: str = "") -> None:
        with self.lock:
            if self.wo_job["running"]:
                raise HTTPException(status_code=409, detail="กำลังดึงข้อมูล Work Order อยู่แล้ว")
            self.wo_stop_event.clear()
            self.wo_job = {
                "running": True,
                "wbs": wbs or "IEE",
                "process": process,
                "message": f"กำลังดึง Work Order (WBS={wbs or 'IEE'})...",
                "summary_imported": 0,
                "details_imported": 0,
                "exported_files": [],
                "logs": [],
                "started_at": datetime.now().strftime("%H:%M:%S"),
                "finished_at": None,
            }
        self.wo_worker = threading.Thread(
            target=self._run_work_order_worker,
            args=(wbs or "IEE", process, tracking_no),
            daemon=True,
        )
        self.wo_worker.start()

    def stop_work_order_fetch(self) -> None:
        self.wo_stop_event.set()
        self.wo_add_log("รับคำสั่งหยุดดึง Work Order...", "warn")

    def _run_work_order_worker(self, wbs: str, process: str, tracking_no: str) -> None:
        export_dir = self.data_dir / "WorkOrderExport"
        try:
            if self.site_cfg.get("mode") == "mock":
                self.wo_add_log(f"[MOCK] กำลังจำลองข้อมูล Work Order WBS={wbs}, Process={process or 'ทั้งหมด'}")
                sum_rows, det_rows = work_order.generate_mock_work_orders(
                    wbs=wbs, process=process, tracking_no=tracking_no
                )
                s_cnt = self.wo_store.upsert_summary(sum_rows)
                d_cnt = self.wo_store.upsert_details(det_rows)
                msg = f"✓ [MOCK] นำเข้า Work Order สำเร็จ (Summary {s_cnt} · Details {d_cnt} แถว)"
                self.wo_add_log(msg, "ok")
                with self.lock:
                    self.wo_job.update(
                        running=False,
                        message=msg,
                        summary_imported=s_cnt,
                        details_imported=d_cnt,
                        finished_at=datetime.now().strftime("%H:%M:%S"),
                    )
                return

            res = work_order.fetch_and_export_work_order(
                cfg=self.site_cfg,
                store=self.wo_store,
                export_dir=export_dir,
                wbs=wbs,
                process=process,
                tracking_no=tracking_no,
                creds=self.creds,
                stop_event=self.wo_stop_event,
                log=lambda m: self.wo_add_log(m, "info"),
            )
            msg = (
                f"✓ Export & นำเข้าสำเร็จ (Summary {res['summary_imported']} · "
                f"Details {res['details_imported']} แถว)"
            )
            self.wo_add_log(msg, "ok")
            with self.lock:
                self.wo_job.update(
                    running=False,
                    message=msg,
                    summary_imported=res["summary_imported"],
                    details_imported=res["details_imported"],
                    exported_files=res["exported_files"],
                    finished_at=datetime.now().strftime("%H:%M:%S"),
                )
        except Exception as exc:
            msg = f"ดึง Work Order ไม่สำเร็จ: {exc}"
            self.wo_add_log(msg, "err")
            with self.lock:
                self.wo_job.update(
                    running=False,
                    message=msg,
                    finished_at=datetime.now().strftime("%H:%M:%S"),
                )

    def work_order_sync_status(self) -> dict[str, Any]:
        with self.lock:
            return dict(self.wo_sync)

    def configure_work_order_sync(
        self,
        enabled: bool,
        interval_minutes: int = 15,
        wbs: str = "IEE",
        process: str = "",
        tracking_no: str = "",
    ) -> dict[str, Any]:
        interval = max(1, min(1440, int(interval_minutes or 15)))
        with self.lock:
            self.wo_sync.update(
                enabled=bool(enabled),
                interval_minutes=interval,
                wbs=(wbs or "IEE").strip() or "IEE",
                process=(process or "").strip(),
                tracking_no=(tracking_no or "").strip(),
            )
            if not enabled:
                self._wo_sync_stop.set()
                self.wo_sync["next_run_at"] = None
                self.wo_sync["last_status"] = "ปิดใช้งาน"
                return dict(self.wo_sync)

            self._wo_sync_stop.clear()
            next_dt = datetime.now() + timedelta(minutes=interval)
            self.wo_sync["next_run_at"] = next_dt.strftime("%H:%M:%S")
            self.wo_sync["last_status"] = f"เปิดใช้งาน (ทุก {interval} นาที)"
            if self._wo_sync_thread is None or not self._wo_sync_thread.is_alive():
                self._wo_sync_thread = threading.Thread(target=self._wo_sync_loop, daemon=True)
                self._wo_sync_thread.start()
            return dict(self.wo_sync)

    def _wo_sync_loop(self) -> None:
        while not self._wo_sync_stop.is_set():
            with self.lock:
                enabled = bool(self.wo_sync["enabled"])
                interval = int(self.wo_sync["interval_minutes"])
                wbs = str(self.wo_sync["wbs"])
                process = str(self.wo_sync["process"])
                tracking_no = str(self.wo_sync["tracking_no"])
            if not enabled:
                break
            if self._wo_sync_stop.wait(interval * 60):
                break
            with self.lock:
                if not self.wo_sync["enabled"]:
                    break
                self.wo_sync["last_run_at"] = datetime.now().strftime("%H:%M:%S")
                self.wo_sync["next_run_at"] = (datetime.now() + timedelta(minutes=interval)).strftime("%H:%M:%S")
            try:
                self.start_work_order_fetch(wbs=wbs, process=process, tracking_no=tracking_no)
                with self.lock:
                    self.wo_sync["last_status"] = f"รันอัตโนมัติเมื่อ {self.wo_sync['last_run_at']}"
            except Exception as exc:
                with self.lock:
                    self.wo_sync["last_status"] = f"Auto-Sync ข้ามรอบ: {exc}"


def create_app(data_dir: str | Path | None = None, settings_path: str | Path | None = None) -> FastAPI:
    root_dir = Path(data_dir) if data_dir else (config.APP_DIR / "mobile_data")
    state = ServerState(root_dir, Path(settings_path) if settings_path else None)

    app = FastAPI(title=f"{APP_NAME} Mobile API", version=APP_VERSION)
    app.add_middleware(GZipMiddleware, minimum_size=800)
    app.state.tf = state

    # ---- API Endpoints ----------------------------------------------

    @app.get("/api/state")
    def get_state():
        return state.snapshot()

    @app.post("/api/auth/login")
    def auth_login(payload: LoginPayload):
        if payload.mock_mode:
            with state.lock:
                state.creds = None
                state.logged_in_user = None
                state.site_cfg["mode"] = "mock"
                fetcher.save_config(state.data_dir, state.site_cfg)
            state._realtime_worker.reset()
            state.add_log("เปลี่ยนเป็นโหมดทดสอบ (Mock) จากมือถือ", "warn")
            return {"ok": True, "mode": "mock"}

        user = payload.username.strip()
        if not user or not payload.password:
            raise HTTPException(status_code=400, detail="กรุณากรอก User ID และรหัสผ่านให้ครบ")
        try:
            fetcher.login(user, payload.password, state.site_cfg)
        except Exception as exc:
            raise HTTPException(status_code=401, detail=str(exc).splitlines()[0][:200]) from None

        with state.lock:
            state.creds = (user, payload.password)
            state.logged_in_user = user
            state.cfg["username"] = user
            config.save(state.cfg, state.settings_path)
            state.site_cfg["mode"] = "browser"
            fetcher.save_config(state.data_dir, state.site_cfg)
        state._realtime_worker.reset()
        state.add_log(f"เข้าสู่ระบบสำเร็จ: {user}", "ok")
        return {"ok": True, "username": user, "mode": "browser"}

    @app.post("/api/auth/logout")
    def auth_logout():
        with state.lock:
            state.creds = None
            state.logged_in_user = None
        state._realtime_worker.reset()
        state.add_log("ออกจากระบบแล้ว (ล้างรหัสผ่านจากหน่วยความจำ)", "info")
        return {"ok": True}

    @app.post("/api/scan/realtime")
    def scan_realtime(payload: RealtimeScanPayload):
        """สแกนและค้นหาแบบเรียลไทม์ (คืนผล PASS/FAIL/Model/Process ทันที และสั่งเปิดหน้าเว็บ MES ได้)"""
        return state.realtime_lookup(
            payload.value,
            field=payload.field,
            save_to_batch=payload.save_to_batch,
            force_live=payload.force_live,
            headless_search=payload.headless_search,
            open_web=payload.open_web,
        )

    @app.post("/api/realtime/open-web")
    def realtime_open_web(payload: RealtimeScanPayload):
        """สแกนสดแล้วเปิดหน้าเว็บ MES บน Chrome ให้ดูอาการทันที"""
        return state.realtime_lookup(
            payload.value,
            field=payload.field,
            save_to_batch=payload.save_to_batch,
            force_live=True,
            headless_search=False,
            open_web=True,
        )

    @app.post("/api/batch/scan")
    def batch_scan(payload: ScanPayload):
        value = payload.value.strip()
        if not value:
            raise HTTPException(status_code=400, detail="ค่าที่สแกนว่างเปล่า")
        with state.lock:
            if value in state.batch_numbers:
                pos = state.batch_numbers.index(value) + 1
                raise HTTPException(status_code=409, detail=f"ยิงซ้ำ! มีอยู่ในลำดับที่ {pos} แล้ว")
            if state.scan_file is None:
                now = datetime.now()
                state.scan_file = (
                    state.data_dir / "Scan" / f"{now:%m-%d-%y}" / f"MobileScan_{now:%Y%m%d_%H%M%S}.txt"
                )
                state.scan_file.parent.mkdir(parents=True, exist_ok=True)
                state.batch_source = state.scan_file.name
            with state.scan_file.open("a", encoding="utf-8") as f:
                f.write(value + "\n")
            state.batch_numbers.append(value)
            state.db.register([value])
            idx = len(state.batch_numbers)
            size = state.tray_size()
            tray, at = excel_writer.slot(idx - 1, size)
            next_tray, next_slot = excel_writer.slot(idx, size)
            state.invalidate_cache()
        return {
            "ok": True,
            "index": idx,
            "number": value,
            "tray": tray,
            "slot": at,
            "next_tray": next_tray,
            "next_slot": next_slot,
            "count": idx,
        }

    @app.post("/api/batch/undo")
    def batch_undo():
        with state.lock:
            if not state.batch_numbers:
                raise HTTPException(status_code=400, detail="ไม่มีรายการให้ยกเลิก")
            removed = state.batch_numbers.pop()
            if state.scan_file is not None and state.scan_file.exists():
                state.scan_file.write_text(
                    ("\n".join(state.batch_numbers) + "\n") if state.batch_numbers else "",
                    encoding="utf-8",
                )
            state.invalidate_cache()
        state.add_log(f"Undo รายการล่าสุด: {removed}", "warn")
        return {"ok": True, "removed": removed, "count": len(state.batch_numbers)}

    @app.post("/api/batch/clear")
    def batch_clear():
        with state.lock:
            state.batch_numbers = []
            state.scan_file = None
            state.batch_source = ""
            state.invalidate_cache()
        state.add_log("เริ่มชุดสแกน/รายการใหม่", "info")
        return {"ok": True}

    @app.post("/api/batch/paste")
    def batch_paste(payload: PastePayload):
        lines, dupes = txt_reader.parse_text_with_stats(payload.text)
        if not lines:
            raise HTTPException(status_code=400, detail="ไม่พบเลข Serial ในข้อความที่วาง")
        now = datetime.now()
        paste_file = state.data_dir / "Paste" / f"{now:%m-%d-%y}" / f"MobilePaste_{now:%Y%m%d_%H%M%S}.txt"
        paste_file.parent.mkdir(parents=True, exist_ok=True)
        paste_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with state.lock:
            state.batch_numbers = lines
            state.scan_file = None
            state.batch_source = paste_file.name
            state.db.register(lines)
            state.invalidate_cache()
        state.add_log(f"นำเข้าจากการวางข้อมูล {len(lines)} เลข (ตัดซ้ำ {dupes})", "ok")
        return {"ok": True, "count": len(lines), "duplicates": dupes, "source": paste_file.name}

    @app.post("/api/batch/upload")
    async def batch_upload(file: UploadFile = File(...)):
        raw = await file.read()
        if not raw:
            raise HTTPException(status_code=400, detail="ไฟล์ที่อัปโหลดว่างเปล่า")
        text = None
        for enc in txt_reader.ENCODINGS:
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            text = raw.decode("utf-8", errors="replace")
        lines, dupes = txt_reader.parse_text_with_stats(text)
        if not lines:
            raise HTTPException(status_code=400, detail="ไม่พบเลข Serial ในไฟล์ .txt")
        now = datetime.now()
        safe_name = excel_writer.INVALID_FILE.sub("-", file.filename or "upload.txt")
        dest = state.data_dir / "Paste" / f"{now:%m-%d-%y}" / f"{now:%H%M%S}_{safe_name}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with state.lock:
            state.batch_numbers = lines
            state.scan_file = None
            state.batch_source = safe_name
            state.db.register(lines)
            state.invalidate_cache()
        state.add_log(f"อัปโหลดไฟล์ {safe_name}: {len(lines)} เลข (ตัดซ้ำ {dupes})", "ok")
        return {"ok": True, "count": len(lines), "duplicates": dupes, "source": safe_name}

    @app.post("/api/search/start")
    def search_start(payload: SearchStartPayload):
        return state.start_search(payload.field, payload.research_mode, payload.headless_search)

    @app.post("/api/search/stop")
    def search_stop():
        state.stop_event.set()
        state.add_log("รับคำสั่งหยุดการค้นหาจากมือถือ...", "warn")
        return {"ok": True}

    @app.get("/api/search/status")
    def search_status():
        return state.snapshot()

    def _scope_numbers(scope: str) -> tuple[list[str] | None, str]:
        if scope == "batch":
            with state.lock:
                nums = list(state.batch_numbers)
                field = state.cfg.get("search_field", "serial")
            if not nums:
                raise HTTPException(status_code=400, detail="ยังไม่มีชุดรายการ Serial ปัจจุบัน")
            label = fetcher.FIELDS.get(field, ("Serial", None))[0].replace(" ", "")
            return nums, label
        if scope == "all":
            return None, "ทั้งหมด"
        if scope == "7d":
            return state.db.numbers_since(7), "ย้อนหลัง7วัน"
        if scope == "30d":
            return state.db.numbers_since(30), "ย้อนหลัง30วัน"
        raise HTTPException(status_code=400, detail="scope ไม่ถูกต้อง (ใช้ batch, all, 7d, 30d)")

    @app.get("/api/results")
    def get_results(scope: str = Query("batch")):
        with state.lock:
            has_batch = bool(state.batch_numbers)
        if scope == "batch" and not has_batch:
            return {
                "kpis": state.kpis(),
                "serials": [],
                "odd_tracking": {"main": None, "items": []},
                "missing": [],
            }
        nums, _ = _scope_numbers(scope)
        records = state.db.results_for(nums)
        history = state.db.history_for(nums)
        missing = state.db.missing_details(nums) if scope == "batch" and nums else []
        trays = state.build_trays(nums) if scope == "batch" and nums else {}
        main, odd = excel_writer.odd_tracking(records) if trays else (None, {})

        # จัดกลุ่มข้อมูลต่อ serial เพื่อแสดงบนจอมือถืออย่างกระชับ
        by_sn_rec: dict[str, list[dict]] = {}
        for r in records:
            by_sn_rec.setdefault(r["number"], []).append(r)
        by_sn_hist: dict[str, list[dict]] = {}
        for h in history:
            by_sn_hist.setdefault(h["number"], []).append(h)

        in_db = set(by_sn_rec)
        by_query = state.db.lookup_map(nums) if nums else {}
        ordered = [sn for n in (nums or []) for sn in by_query.get(n, [n]) if sn in in_db]
        sn_order = list(dict.fromkeys([*ordered, *by_sn_rec.keys()]))

        serial_cards = []
        for sn in sn_order:
            recs = by_sn_rec[sn]
            hist = by_sn_hist.get(sn, [])
            tray, at = trays.get(sn, (None, None))
            models = list(dict.fromkeys(r["model"] for r in recs if r.get("model")))
            trackings = list(dict.fromkeys(r["tracking"] for r in recs if r.get("tracking")))
            has_fail = any((r.get("result") or "").lower() == "fail" for r in (hist or recs))
            latest_fail = any((r.get("result") or "").lower() == "fail" for r in recs)

            # สรุป History ต่อ Process
            procs: dict[str, list[dict]] = {}
            for h in hist:
                procs.setdefault(h["process"], []).append(h)
            proc_list = []
            for proc_name, hs in procs.items():
                results_seq, counts, symptoms, stations = excel_writer._entries(hs)
                proc_list.append(
                    {
                        "process": proc_name,
                        "entries": len(hs),
                        "pass": counts["pass"],
                        "fail": counts["fail"],
                        "latest": results_seq[-1],
                        "sequence": excel_writer._runs(results_seq),
                        "symptom": symptoms or "",
                        "station": stations or "",
                    }
                )
            serial_cards.append(
                {
                    "serial": sn,
                    "tray": tray,
                    "slot": at,
                    "model": ", ".join(models),
                    "tracking": ", ".join(trackings),
                    "is_odd": sn in odd,
                    "ever_failed": has_fail,
                    "latest_fail": latest_fail,
                    "process_count": len(recs),
                    "history_count": len(hist),
                    "processes": proc_list,
                }
            )

        odd_items = [
            {
                "serial": sn,
                "tray": trays.get(sn, (None, None))[0],
                "slot": trays.get(sn, (None, None))[1],
                "trackings": ts,
            }
            for sn, ts in odd.items()
        ]
        missing_out = [
            {
                **m,
                "tray": trays.get(m["number"], (None, None))[0],
                "slot": trays.get(m["number"], (None, None))[1],
            }
            for m in missing
        ]
        return {
            "kpis": excel_writer.compute_kpis(records, history, missing=missing, trays=trays),
            "serials": serial_cards,
            "odd_tracking": {"main": main, "items": odd_items},
            "missing": missing_out,
        }

    @app.get("/api/export/excel")
    def export_excel(scope: str = Query("batch"), process: str = Query("")):
        nums, label = _scope_numbers(scope)
        records = state.db.results_for(nums)
        missing = state.db.missing_details(nums) if scope == "batch" and nums else []
        if not records and not missing:
            raise HTTPException(status_code=400, detail="ยังไม่มีข้อมูลให้ส่งออก Excel")
        in_db = {r["number"] for r in records}
        by_query = state.db.lookup_map(nums) if nums else {}
        ordered = [sn for n in (nums or []) for sn in by_query.get(n, [n]) if sn in in_db]
        sn_list = list(dict.fromkeys([*ordered, *(r["number"] for r in records)]))
        trays = state.build_trays(nums) if scope == "batch" else {}
        proc_val = process.strip() or None

        path = excel_writer.export_path(state.data_dir, label)
        excel_writer.write(
            path,
            records,
            state.db.history_for(nums),
            title=f"Mobile · {label}",
            order=sn_list,
            trays=trays,
            process=proc_val,
            missing=missing,
        )
        sn_path = path.with_name(path.stem + "_Serial.txt")
        sn_path.write_text("\n".join(sn_list), encoding="utf-8")
        return FileResponse(
            path,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=path.name,
        )

    @app.get("/api/export/csv")
    def export_csv(scope: str = Query("batch")):
        nums, label = _scope_numbers(scope)
        records = state.db.results_for(nums)
        if not records:
            raise HTTPException(status_code=400, detail="ยังไม่มีข้อมูลให้ส่งออก CSV")
        trays = state.build_trays(nums) if scope == "batch" else {}
        path = excel_writer.export_path(state.data_dir, label, suffix=".csv")
        excel_writer.write_csv(path, records, trays=trays)
        return FileResponse(path, media_type="text/csv; charset=utf-8", filename=path.name)

    @app.get("/api/export/serials")
    def export_serials(scope: str = Query("batch")):
        nums, label = _scope_numbers(scope)
        records = state.db.results_for(nums)
        in_db = {r["number"] for r in records}
        by_query = state.db.lookup_map(nums) if nums else {}
        ordered = [sn for n in (nums or []) for sn in by_query.get(n, [n]) if sn in in_db]
        sn_list = list(dict.fromkeys([*ordered, *(r["number"] for r in records)]))
        if not sn_list:
            raise HTTPException(status_code=400, detail="ยังไม่มี Serial ที่ค้นเจอให้ส่งออก")
        return PlainTextResponse(
            "\n".join(sn_list) + "\n",
            headers={"Content-Disposition": f'attachment; filename="{label}_Serial.txt"'},
        )

    @app.put("/api/settings")
    def update_settings(payload: SettingsPayload):
        with state.lock:
            if state.worker and state.worker.is_alive():
                raise HTTPException(status_code=409, detail="กรุณาหยุดการค้นหาก่อนแก้การตั้งค่า")
            site = dict(state.site_cfg)
            if payload.mode in ("browser", "mock"):
                site["mode"] = payload.mode
            if payload.trace_url is not None:
                url = payload.trace_url.strip()
                if not url.startswith(("http://", "https://")):
                    raise HTTPException(status_code=400, detail="URL ต้องขึ้นต้นด้วย http:// หรือ https://")
                site["trace_url"] = url
            if payload.wbs_filter is not None:
                if isinstance(payload.wbs_filter, str):
                    site["wbs_filter"] = [w.strip() for w in payload.wbs_filter.split(",") if w.strip()]
                else:
                    site["wbs_filter"] = [str(w).strip() for w in payload.wbs_filter if str(w).strip()]
            if payload.days_back is not None:
                site["days_back"] = max(1, int(payload.days_back))
            if payload.delay_seconds is not None:
                site["delay_seconds"] = max(0.0, float(payload.delay_seconds))
            if payload.timeout_seconds is not None:
                site["timeout_seconds"] = max(5, int(payload.timeout_seconds))
            if payload.max_retries is not None:
                site["max_retries"] = max(0, int(payload.max_retries))
            if payload.login_wait_minutes is not None:
                site["login_wait_minutes"] = max(1, int(payload.login_wait_minutes))
            if payload.headless_search is not None:
                site["headless_search"] = bool(payload.headless_search)
                state.cfg["headless_search"] = bool(payload.headless_search)

            if payload.tray_sizes is not None:
                if isinstance(payload.tray_sizes, str):
                    state.cfg["tray_sizes"] = config.parse_tray_sizes_text(payload.tray_sizes)
                else:
                    state.cfg["tray_sizes"] = config.normalize_tray_sizes(payload.tray_sizes)
            if payload.tray is not None:
                sizes = config.normalize_tray_sizes(state.cfg.get("tray_sizes"))
                if payload.tray in sizes:
                    state.cfg["tray"] = payload.tray

            fetcher.save_config(state.data_dir, site)
            state.site_cfg = site
            config.save(state.cfg, state.settings_path)
            state.invalidate_cache()
        state.add_log("อัปเดตการตั้งค่าเรียบร้อยแล้ว", "ok")
        return state.snapshot()

    @app.post("/api/db/clear")
    def clear_db(payload: ClearDbPayload):
        with state.lock:
            if state.worker and state.worker.is_alive():
                raise HTTPException(status_code=409, detail="รอให้ค้นหาเสร็จก่อนค่อยล้างฐานข้อมูล")
            bak_name = None
            if payload.backup:
                bak = state.db.backup()
                bak_name = bak.name
            state.db.close()
            (state.data_dir / "tracking.db").unlink(missing_ok=True)
            state.db = Database(state.data_dir)
            state.invalidate_cache()
        state.add_log(
            f"ล้างฐานข้อมูลแล้ว" + (f" (สำรองไว้ที่ {bak_name})" if bak_name else ""),
            "warn",
        )
        return {"ok": True, "backup": bak_name}

    # ---- Auto SIIX API (ครบทั้ง 4 โหมด + ดาวน์โหลดผลลัพธ์) ------------

    @app.get("/api/auto/state")
    def auto_state():
        return state.auto_snapshot()

    @app.post("/api/auto/trace-record")
    def auto_trace_record(payload: AutoTraceRecordPayload):
        tracking = payload.tracking.strip()
        if not auto_siix.RE_TRACKING.match(tracking):
            raise HTTPException(
                status_code=400,
                detail="รูปแบบ Tracking ไม่ถูกต้อง (ต้องเป็นตัวเลข-Lot เช่น 1234567890-1)",
            )
        serials = state.resolve_auto_serials(payload.serials)
        if not serials:
            raise HTTPException(
                status_code=400,
                detail="ยังไม่มี Serial — สแกน วางเลข หรืออัปโหลดไฟล์ .txt ในแท็บสแกนก่อน",
            )
        jobs = [{"id": "mobile_1", "file": "MobileBatch", "tracking": tracking, "serials": serials}]
        cfg = {"judge": payload.judge or auto_siix.PROC_FROM_WEB, "verify": bool(payload.verify)}
        return state.start_auto_job(
            "Trace Record",
            len(serials),
            lambda web, log_fn, prog_fn, log_dir, flags: auto_siix.run_trace_record_job(
                web, jobs, cfg, log_dir, log=log_fn, progress_cb=prog_fn, flags=flags
            ),
        )

    @app.post("/api/auto/rework")
    def auto_rework(payload: AutoReworkPayload):
        serials = state.resolve_auto_serials(payload.serials)
        if not serials:
            raise HTTPException(
                status_code=400,
                detail="ยังไม่มี Serial — สแกน วางเลข หรืออัปโหลดไฟล์ .txt ในแท็บสแกนก่อน",
            )
        if not payload.defect.strip() or not payload.action.strip():
            raise HTTPException(status_code=400, detail="Defect Symptom และ Rework Action ต้องไม่ว่าง")
        cfg = {
            "error_msg": payload.error_msg.strip() or auto_siix.RW_ERROR_MSG,
            "position": payload.position.strip(),
            "defect": payload.defect.strip(),
            "action": payload.action.strip(),
        }
        return state.start_auto_job(
            "Rework 13 ขั้น",
            len(serials),
            lambda web, log_fn, prog_fn, log_dir, flags: auto_siix.run_production_rework_job(
                web, serials, cfg, log_dir, log=log_fn, progress_cb=prog_fn, flags=flags
            ),
        )

    @app.post("/api/auto/cancel-sn")
    def auto_cancel_sn(payload: AutoCancelPayload):
        serials = state.resolve_auto_serials(payload.serials)
        if not serials:
            raise HTTPException(
                status_code=400,
                detail="ยังไม่มี Serial — สแกน วางเลข หรืออัปโหลดไฟล์ .txt ในแท็บสแกนก่อน",
            )
        if payload.cancel_mode not in ("single", "cascade", "web"):
            raise HTTPException(status_code=400, detail="cancel_mode ต้องเป็น single, cascade หรือ web")
        cfg = {
            "start_process": payload.start_process or auto_siix.PROC_FROM_WEB,
            "cancel_mode": payload.cancel_mode,
            "try_next": bool(payload.try_next),
            "stop_after_one": bool(payload.stop_after_one),
        }
        return state.start_auto_job(
            "Cancel SN",
            len(serials),
            lambda web, log_fn, prog_fn, log_dir, flags: auto_siix.run_cancel_sn_job(
                web, serials, cfg, log_dir, log=log_fn, progress_cb=prog_fn, flags=flags
            ),
        )

    @app.post("/api/auto/analysis")
    def auto_analysis(payload: AutoAnalysisPayload):
        serials = state.resolve_auto_serials(payload.serials)
        if not serials:
            raise HTTPException(
                status_code=400,
                detail="ยังไม่มี Serial — สแกน วางเลข หรืออัปโหลดไฟล์ .txt ในแท็บสแกนก่อน",
            )
        return state.start_auto_job(
            "Trace Analysis",
            len(serials),
            lambda web, log_fn, prog_fn, log_dir, flags: auto_siix.run_engineer_analysis_job(
                web, serials, log_dir, log=log_fn, progress_cb=prog_fn, flags=flags
            ),
        )

    @app.post("/api/auto/stop")
    def auto_stop():
        state.auto_flags.request_stop()
        state.auto_add_log("⏸ รับคำสั่งหยุดจากมือถือ (จะหยุดหลังทำตัวปัจจุบันเสร็จ)")
        return {"ok": True}

    @app.post("/api/auto/emergency-stop")
    def auto_emergency_stop():
        state.auto_flags.request_emergency()
        state.auto_add_log("‼ รับคำสั่งหยุดฉุกเฉินทันทีจากมือถือ!")
        return {"ok": True}

    @app.get("/api/auto/file/{filename}")
    def auto_download_file(filename: str):
        safe = Path(filename).name
        if safe != filename or ".." in filename or "/" in filename or "\\" in filename:
            raise HTTPException(status_code=400, detail="ชื่อไฟล์ไม่ถูกต้อง")
        log_dir = state.auto_log_dir().resolve()
        target = (log_dir / safe).resolve()
        if target.parent != log_dir or not target.is_file():
            raise HTTPException(status_code=404, detail="ไม่พบไฟล์ผลลัพธ์")
        media = "application/octet-stream"
        if target.suffix.lower() == ".csv":
            media = "text/csv; charset=utf-8"
        elif target.suffix.lower() == ".xlsx":
            media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        elif target.suffix.lower() == ".txt":
            media = "text/plain; charset=utf-8"
        return FileResponse(target, media_type=media, filename=target.name)

    # ---- Work Order (/traceability/trace#2) ---------------------------

    @app.get("/api/work-orders")
    def work_order_search(
        wbs: str = "",
        process: str = "",
        tracking_no: str = "",
        material: str = "",
        lot: str = "",
        q: str = "",
        limit: int = Query(default=200, ge=1, le=2000),
        offset: int = Query(default=0, ge=0),
    ):
        data = state.wo_store.search(
            wbs=wbs,
            process=process,
            tracking_no=tracking_no,
            material=material,
            lot=lot,
            query=q,
            limit=limit,
            offset=offset,
        )
        data["job"] = state.work_order_status()
        return data

    @app.get("/api/work-orders/summary")
    def work_order_summary(wbs: str = "", process: str = "", tracking_no: str = ""):
        return state.wo_store.summarize(wbs=wbs, process=process, tracking_no=tracking_no)

    @app.post("/api/work-orders/fetch")
    def work_order_fetch_start(payload: WorkOrderFetchPayload):
        state.start_work_order_fetch(
            wbs=payload.wbs,
            process=payload.process,
            tracking_no=payload.tracking_no,
        )
        return {"ok": True, "job": state.work_order_status()}

    @app.post("/api/work-orders/fetch/stop")
    def work_order_fetch_stop():
        state.stop_work_order_fetch()
        return {"ok": True}

    @app.get("/api/work-orders/fetch/status")
    def work_order_fetch_status():
        return state.work_order_status()

    @app.post("/api/work-orders/import")
    async def work_order_import(
        file: UploadFile = File(...),
        wbs: str = Query(default="IEE"),
    ):
        raw = await file.read()
        if not raw:
            raise HTTPException(status_code=400, detail="ไฟล์ว่างเปล่า")
        fname = (file.filename or "").lower()
        sum_cnt = 0
        det_cnt = 0
        if fname.endswith((".xlsx", ".xlsm")):
            sum_rows, det_rows = work_order.parse_work_order_xlsx_bytes(raw, default_wbs=wbs or "IEE")
            sum_cnt = state.wo_store.upsert_summary(sum_rows)
            det_cnt = state.wo_store.upsert_details(det_rows)
        else:
            kind, rows = work_order.parse_work_order_csv_bytes(raw, default_wbs=wbs or "IEE")
            if kind == "summary":
                sum_cnt = state.wo_store.upsert_summary(rows)
            else:
                det_cnt = state.wo_store.upsert_details(rows)
        return {"ok": True, "summary_imported": sum_cnt, "details_imported": det_cnt}

    @app.get("/api/work-orders/export/csv")
    def work_order_export_csv(
        wbs: str = "",
        process: str = "",
        tracking_no: str = "",
        q: str = "",
    ):
        data = state.wo_store.search(
            wbs=wbs, process=process, tracking_no=tracking_no, query=q, limit=5000, offset=0
        )
        csv_text = work_order.export_work_orders_csv_text(data["summary_rows"], data["details_rows"])
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        return PlainTextResponse(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="work_order_{wbs or "ALL"}_{ts}.csv"'},
        )

    @app.get("/api/work-orders/export/excel")
    def work_order_export_excel(
        wbs: str = "",
        process: str = "",
        tracking_no: str = "",
        q: str = "",
    ):
        data = state.wo_store.search(
            wbs=wbs, process=process, tracking_no=tracking_no, query=q, limit=5000, offset=0
        )
        summary_data = state.wo_store.summarize(wbs=wbs, process=process, tracking_no=tracking_no)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = state.data_dir / "WorkOrderExport" / f"work_order_{wbs or 'ALL'}_{ts}.xlsx"
        work_order.export_work_orders_xlsx(summary_data, data["summary_rows"], data["details_rows"], out_path)
        return FileResponse(
            out_path,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=out_path.name,
        )

    @app.post("/api/work-orders/clear")
    def work_order_clear():
        state.wo_store.clear()
        return {"ok": True}

    @app.get("/api/work-orders/sync")
    def work_order_sync_get():
        return state.work_order_sync_status()

    @app.put("/api/work-orders/sync")
    def work_order_sync_put(payload: WorkOrderSyncPayload):
        return state.configure_work_order_sync(
            enabled=payload.enabled,
            interval_minutes=payload.interval_minutes,
            wbs=payload.wbs,
            process=payload.process,
            tracking_no=payload.tracking_no,
        )

    # ---- เสิร์ฟหน้าเว็บ Mobile PWA & Work Order Dashboard -----------

    @app.get("/", include_in_schema=False)
    def serve_index():
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/work-order", include_in_schema=False)
    def serve_work_order_dashboard():
        return FileResponse(WEB_DIR / "work_order.html")

    if WEB_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    return app


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = argparse.ArgumentParser(description=f"{APP_NAME} - Mobile PWA & Factory Server")
    parser.add_argument("--host", default="0.0.0.0", help="Host (default 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8000, help="Port (default 8000)")
    parser.add_argument(
        "--https",
        action="store_true",
        help="Enable HTTPS with auto-generated self-signed SSL cert for mobile camera scanning",
    )
    parser.add_argument(
        "--data-dir",
        default=str(config.APP_DIR / "mobile_data"),
        help="Data directory for tracking.db, Excel, Scan, and site_config.json",
    )
    parser.add_argument(
        "--verbose-log",
        action="store_true",
        help="Show per-request HTTP access logs in terminal (off by default for smoother Windows performance)",
    )
    args = parser.parse_args()

    import uvicorn

    lan_ip = detect_lan_ip()
    scheme = "https" if args.https else "http"
    ssl_kwargs: dict[str, Any] = {}
    if args.https:
        try:
            cert_path, key_path = ensure_self_signed_cert(Path(args.data_dir) / "ssl", lan_ip)
        except RuntimeError as exc:
            print(f"[ERROR] {exc}")
            sys.exit(1)
        ssl_kwargs["ssl_certfile"] = str(cert_path)
        ssl_kwargs["ssl_keyfile"] = str(key_path)

    print("=" * 64)
    print(f"  {APP_NAME} v{APP_VERSION} - Mobile Server ({scheme.upper()})")
    print("=" * 64)
    print(f"  Local  : {scheme}://127.0.0.1:{args.port}")
    print(f"  Mobile : {scheme}://{lan_ip}:{args.port}")
    print(f"  Data   : {Path(args.data_dir).resolve()}")
    print("=" * 64)
    if args.https:
        print("  HTTPS ready for Android & iPhone live camera scanning!")
        print("  First time on phone: tap Advanced -> Proceed (Chrome)")
        print("  or Show Details -> Visit this website (Safari).")
    else:
        print("  Tip: for live camera scanning on phone, run with --https:")
        print(f"    python web_server.py --host 0.0.0.0 --port {args.port} --https")
    print("=" * 64)

    uvicorn.run(
        create_app(data_dir=args.data_dir),
        host=args.host,
        port=args.port,
        access_log=args.verbose_log,
        timeout_keep_alive=30,
        **ssl_kwargs,
    )


if __name__ == "__main__":
    main()
