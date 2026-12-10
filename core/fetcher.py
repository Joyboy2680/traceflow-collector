"""ดึงข้อมูลจากระบบ Traceability (Thai SIIX MES หรือระบบที่ตั้งค่า URL เอง)

หน้าเว็บตอนกด SEARCH จะยิง POST /api/trace-data/trace-data-inquiry
แล้วได้แถวของตาราง "Traceability PCBs" กลับมา และเมื่อคลิกแถวจะยิง trace-his-by-serial

ปรับปรุงจากเวอร์ชันต้นฉบับ:
- รองรับปุ่มหยุดการค้นหา (stop_event) ตอบสนองทันทีไม่ต้องปิด Chrome
- มีระบบ Auto-Retry พร้อมหน่วงเวลา (backoff) เมื่อเครือข่ายสะดุดหรือโหลดช้า
- ตรวจจับและ Auto-Relogin กลางคันได้หาก session หมดอายุระหว่างค้นชุดใหญ่
- รองรับโหมดซ่อนหน้าต่าง Chrome (headless_search) เมื่อล็อกอินไว้แล้ว
- ใช้ปุ่ม CLEAR และรอแถว MUI DataGrid แสดงผลจริงก่อนคลิก ลดโอกาสคลิกพลาด
- ไม่แกะ/ถอดรหัส token และไม่บันทึกรหัสผ่านลงดิสก์เด็ดขาด
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin

from core.config import APP_DIR, local_browser_profile_dir, safe_write_text

CONFIG_NAME = "site_config.json"
PROFILE_DIR = local_browser_profile_dir("browser_profile")
INQUIRY = "trace-data-inquiry"    # ตาราง Traceability PCBs (กด SEARCH)
HISTORY = "trace-his-by-serial"   # ตาราง History S/N (คลิกแถวในตาราง PCBs)

# ช่องที่เลือกใส่เลขได้: key ใน API -> (ชื่อที่แสดงในโปรแกรม, regex ของ label ในหน้าเว็บ)
FIELDS = {
    "serial": ("Serial", re.compile(r"^\s*serial\s*\*?\s*$", re.I)),
    "panelSerial": ("Panel Serial", re.compile(r"^\s*panel\s*serial", re.I)),
    "serialAssy": ("Serial Assembly", re.compile(r"^\s*serial\s*ass", re.I)),
}

DEFAULT_CONFIG = {
    "mode": "browser",
    "trace_url": "http://10.0.210.9/traceability/trace#1",
    "days_back": 180,
    "wbs_filter": ["IEE", "19005419"],
    "delay_seconds": 0.5,
    "timeout_seconds": 30,
    "login_wait_minutes": 5,
    "max_retries": 2,
    "retry_backoff_seconds": 1.5,
    "headless_search": False,
}


class Abort(Exception):
    """หยุดทั้งรอบการค้นหา (ปิด Chrome / รอ login นานเกิน / ตั้งค่าไม่ถูกต้อง)"""


class Cancelled(Abort):
    """ผู้ใช้กดหยุดการค้นหาเอง"""


class LoginError(Abort):
    """User ID หรือรหัสผ่านไม่ถูกต้อง / เข้าสู่ระบบไม่ผ่าน"""


def _check_stop(stop_event: threading.Event | None) -> None:
    if stop_event and stop_event.is_set():
        raise Cancelled("ผู้ใช้สั่งหยุดการค้นหา")


def _sleep_interruptible(seconds: float, stop_event: threading.Event | None) -> None:
    """หน่วงเวลาแบบเช็ค stop_event ทุก 0.1 วินาที เพื่อให้หยุดได้ทันใจ"""
    if seconds <= 0:
        _check_stop(stop_event)
        return
    if stop_event is None:
        time.sleep(seconds)
        return
    end = time.monotonic() + seconds
    while True:
        _check_stop(stop_event)
        rem = end - time.monotonic()
        if rem <= 0:
            break
        stop_event.wait(min(0.1, rem))


def load_config(folder: str | Path) -> tuple[dict, Path]:
    """อ่าน site_config.json จากโฟลเดอร์ปลายทาง; ถ้าไม่มีให้สร้างให้"""
    path = Path(folder) / CONFIG_NAME
    cfg = dict(DEFAULT_CONFIG)
    cfg["wbs_filter"] = list(DEFAULT_CONFIG["wbs_filter"])
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update({k: v for k, v in saved.items() if k in DEFAULT_CONFIG})
        except (json.JSONDecodeError, OSError):
            pass
    # ตรวจสอบชนิดค่าให้ปลอดภัยเสมอ
    cfg["days_back"] = max(1, int(cfg.get("days_back") or DEFAULT_CONFIG["days_back"]))
    cfg["delay_seconds"] = max(0.0, float(cfg.get("delay_seconds", DEFAULT_CONFIG["delay_seconds"])))
    cfg["timeout_seconds"] = max(5, int(cfg.get("timeout_seconds") or DEFAULT_CONFIG["timeout_seconds"]))
    cfg["login_wait_minutes"] = max(1, int(cfg.get("login_wait_minutes") or DEFAULT_CONFIG["login_wait_minutes"]))
    cfg["max_retries"] = max(0, int(cfg.get("max_retries", DEFAULT_CONFIG["max_retries"])))
    cfg["retry_backoff_seconds"] = max(
        0.0, float(cfg.get("retry_backoff_seconds", DEFAULT_CONFIG["retry_backoff_seconds"]))
    )
    cfg["headless_search"] = bool(cfg.get("headless_search", False))
    raw_wbs = cfg.get("wbs_filter")
    if isinstance(raw_wbs, str):
        cfg["wbs_filter"] = [w.strip() for w in raw_wbs.split(",") if w.strip()]
    elif isinstance(raw_wbs, list):
        cfg["wbs_filter"] = [str(w).strip() for w in raw_wbs if str(w).strip()]
    else:
        cfg["wbs_filter"] = []
    save_config(folder, cfg)
    return cfg, path


def save_config(folder: str | Path, cfg: dict) -> Path:
    path = Path(folder) / CONFIG_NAME
    clean = {k: cfg.get(k, v) for k, v in DEFAULT_CONFIG.items()}
    return safe_write_text(path, json.dumps(clean, indent=2, ensure_ascii=False))


def _record(row: dict) -> dict:
    """แปลงแถวจาก API เป็นรูปแบบมาตรฐานสำหรับ DB และ Excel"""
    return {
        "wbs": row.get("wbselem"),
        "serial": row.get("serial"),
        "model": row.get("model"),
        "tracking": row.get("tracking"),
        "process": row.get("process"),
        "result": row.get("resultDesc"),
        "station": row.get("stationName"),
        "lot": row.get("lot"),
        "item_code": row.get("itemCd"),
        "pass": f"{row.get('passCount')}/{row.get('maxPassCount')}",
        "fail": f"{row.get('failCount')}/{row.get('maxFailCount')}",
        "panel_serial": row.get("panalSerial"),  # สะกดตาม API ต้นทาง
        "serial_assy": row.get("serialAssy"),
        "error": row.get("errorMsg"),
        "updated": row.get("updateAt"),
    }


def _history_record(row: dict) -> dict:
    """แปลงแถว History S/N พร้อมแปลงเวลา UTC เป็นเวลาเครื่อง"""
    at = row.get("createAt") or ""
    try:
        at = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        pass
    return {
        "id": row.get("id"),
        "serial": row.get("serial"),
        "wbs": row.get("wbselem"),
        "model": row.get("model"),
        "tracking": row.get("tracking"),
        "process": row.get("process"),
        "result": row.get("resultDesc"),
        "station": row.get("stationName"),
        "lot": row.get("lot"),
        "symptom": row.get("errorMsg") or "",
        "at": at,
    }


def _date_range(cfg: dict) -> tuple[str, str]:
    end = datetime.now()
    start = end - timedelta(days=int(cfg.get("days_back", 180)))
    return start.strftime("%Y-%m-%d 00:00:00"), end.strftime("%Y-%m-%d 23:59:59")


# --------------------------------------------------------------------
# เข้าสู่ระบบผ่านฟอร์มหน้า /login (ไม่บันทึกรหัสผ่านลงเครื่อง)
# --------------------------------------------------------------------


def _login_url(cfg: dict) -> str:
    return urljoin(cfg["trace_url"], "/login")


def _is_profile_locked_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "existing browser session",
            "profile is already in use",
            "processsingleton",
            "singletonlock",
            "user data directory is already in use",
        )
    )


def _launch(pw, headless: bool, profile_dir: Path | None = None):
    """เปิด Chrome/Edge ของเครื่อง; หากโปรไฟล์ถูกใช้งานอยู่จะสลับไปเปิดหน้าต่างอิสระให้อัตโนมัติ"""
    target_profile = Path(profile_dir) if profile_dir else PROFILE_DIR
    args = [
        "--disable-extensions",
        "--disable-background-networking",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if not headless:
        args.append("--start-maximized")
    last_exc: Exception | None = None

    for channel in ("chrome", "msedge"):
        try:
            ctx = pw.chromium.launch_persistent_context(
                target_profile,
                channel=channel,
                headless=headless,
                no_viewport=not headless,
                args=args,
            )
            return ctx, None
        except Exception as exc:
            last_exc = exc
            if _is_profile_locked_error(exc):
                try:
                    browser = pw.chromium.launch(
                        channel=channel,
                        headless=headless,
                        args=args,
                    )
                    ctx = browser.new_context(no_viewport=not headless)
                    return ctx, browser
                except Exception as exc2:
                    last_exc = exc2
                    continue

    raise Abort(f"เปิด Chrome ไม่ได้ (ตรวจสอบว่ามี Google Chrome ติดตั้งอยู่): {last_exc}") from last_exc


def _submit_login(page, username: str, password: str, timeout: int = 20_000) -> None:
    """กรอกฟอร์ม login แล้วกด LOGIN; ไม่ผ่านให้ raise LoginError"""
    user_box = page.get_by_label(re.compile(r"user id|email", re.I)).first
    user_box.wait_for(timeout=timeout)
    user_box.fill(username)
    page.get_by_label(re.compile(r"password", re.I)).first.fill(password)
    page.get_by_role("button", name=re.compile(r"^\s*login\s*$", re.I)).first.click()
    try:
        page.wait_for_url(lambda url: "/login" not in url, timeout=timeout)
    except Exception:
        msg = ""
        try:
            alerts = page.locator(
                "[role=alert], .MuiAlert-message, .MuiSnackbarContent-message, .Mui-error"
            ).locator("visible=true")
            msg = " ".join(t.strip() for t in alerts.all_inner_texts() if t.strip())
        except Exception:
            pass
        raise LoginError(msg[:200] or "User ID หรือรหัสผ่านไม่ถูกต้อง") from None


def login(username: str, password: str, cfg: dict = DEFAULT_CONFIG) -> None:
    """ตรวจสอบชื่อผู้ใช้/รหัสผ่านกับเว็บจริงแบบซ่อนหน้าต่าง"""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        ctx, extra_browser = _launch(pw, headless=True)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(_login_url(cfg), wait_until="domcontentloaded")
            had_storage = page.evaluate("() => { const n = localStorage.length; localStorage.clear(); return n > 0; }")
            if had_storage:
                page.goto(_login_url(cfg), wait_until="domcontentloaded")
            _submit_login(page, username, password)
        finally:
            try:
                ctx.close()
            finally:
                if extra_browser is not None:
                    extra_browser.close()


# --------------------------------------------------------------------
# โหมด Browser (Playwright + Chrome)
# --------------------------------------------------------------------


class BrowserSearch:
    """ควบคุม Chrome หนึ่งหน้าต่างตลอดรอบการค้นหา พร้อม Retry, Auto-Relogin และ StopEvent"""

    def __init__(
        self,
        cfg: dict,
        log: Callable[[str], None],
        creds: tuple[str, str] | None = None,
        stop_event: threading.Event | None = None,
        profile_dir: Path | None = None,
    ):
        self.cfg = cfg
        self.log = log
        self.creds = creds
        self.stop_event = stop_event
        self.profile_dir = profile_dir
        self.headless = bool(cfg.get("headless_search", False))
        self.pw = None
        self.ctx = None
        self.extra_browser = None
        self.page = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        _check_stop(self.stop_event)
        self.pw = sync_playwright().start()
        try:
            self.ctx, self.extra_browser = _launch(
                self.pw, headless=self.headless, profile_dir=self.profile_dir
            )
            if self.extra_browser is not None:
                self.log("โปรไฟล์ Chrome หลักกำลังถูกใช้งาน — เปิดหน้าต่างอิสระให้อัตโนมัติ")
        except Abort:
            self.pw.stop()
            raise
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.page.route(f"**/{INQUIRY}", self._widen_dates)
        self.page.goto(self.cfg["trace_url"])
        self._wait_ready()
        return self

    def __exit__(self, *exc):
        try:
            if self.ctx:
                self.ctx.close()
        except Exception:
            pass
        try:
            if self.extra_browser:
                self.extra_browser.close()
        except Exception:
            pass
        if self.pw:
            try:
                self.pw.stop()
            except Exception:
                pass

    def _widen_dates(self, route) -> None:
        """ขยายช่วงวันที่ในคำขอค้นหาให้ย้อนหลัง days_back วัน"""
        if route.request.method != "POST":
            return route.continue_()
        try:
            body = json.loads(route.request.post_data or "{}")
        except (ValueError, TypeError):
            return route.continue_()
        if not isinstance(body, dict) or not any(body.get(k) for k in FIELDS):
            return route.continue_()
        body["startDate"], body["endDate"] = _date_range(self.cfg)
        route.continue_(post_data=json.dumps(body))

    def _visible(self, locator):
        return locator.locator("visible=true").first

    def _field_box(self, field: str):
        return self._visible(self.page.get_by_label(FIELDS[field][1]))

    def _serial_box(self):
        return self._field_box("serial")

    def _check_open(self) -> None:
        _check_stop(self.stop_event)
        if self.page.is_closed():
            raise Abort("หน้าต่าง Chrome ถูกปิด")

    def _open_inquiry(self, timeout: int) -> bool:
        """คลิกแท็บ TRACE INQUIRY และรอจนเห็นช่อง Serial"""
        tab = self.page.get_by_role("tab", name=re.compile(r"trace\s*inquiry", re.I)).or_(
            self.page.get_by_text(re.compile(r"^\s*trace\s*inquiry\s*$", re.I))
        )
        try:
            tab = self._visible(tab)
            tab.wait_for(timeout=timeout)
            tab.click()
            self._serial_box().wait_for(timeout=timeout)
            return True
        except Exception:
            return False

    def _wait_ready(self) -> None:
        """พาไปถึงหน้า TRACE INQUIRY; ถ้าติดหน้า login จะ login อัตโนมัติหรือรอผู้ใช้"""
        # รอหน้าเว็บโหลด/redirect สั้นๆ ก่อน (ไม่รอค้าง 15 วิถ้าเด้งไป /login แล้ว)
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=5_000)
        except Exception:
            pass
        if "/login" not in self.page.url:
            if self._open_inquiry(4_000):
                return
        self._check_open()
        if "/login" in self.page.url:
            if self.creds:
                self.log("กำลังเข้าสู่ระบบ MES อัตโนมัติ...")
                _submit_login(self.page, *self.creds)
                self.page.goto(self.cfg["trace_url"], wait_until="domcontentloaded")
                if self._open_inquiry(15_000):
                    self.log("เข้าสู่ระบบสำเร็จ")
                    return
                raise Abort("เข้าสู่ระบบแล้วแต่หาหน้า TRACE INQUIRY ไม่เจอ")
            if self.headless:
                raise Abort("session หมดอายุในโหมดซ่อน Chrome — กรุณาเข้าสู่ระบบใหม่หรือปิดโหมดซ่อน Chrome")
        elif self._open_inquiry(10_000):
            return
        if self.headless:
            raise Abort("โหลดหน้า TRACE INQUIRY ไม่สำเร็จในโหมดซ่อน Chrome")

        self.log("กรุณาเข้าสู่ระบบในหน้าต่าง Chrome ที่เปิดขึ้นมา...")
        deadline = time.time() + self.cfg["login_wait_minutes"] * 60
        last_nav = 0.0
        while time.time() < deadline:
            self._check_open()
            try:
                logged_in = self.page.evaluate("!!localStorage.getItem('accessToken')")
            except Exception:
                logged_in = False
            if logged_in:
                if "/traceability/trace" not in self.page.url and time.time() - last_nav > 15:
                    self.page.goto(self.cfg["trace_url"])
                    last_nav = time.time()
                if self._open_inquiry(5_000):
                    self.log("เข้าสู่ระบบสำเร็จ")
                    return
            _sleep_interruptible(1.0, self.stop_event)
        raise Abort(f"รอเข้าสู่ระบบนานเกิน {self.cfg['login_wait_minutes']} นาที")

    def _recover_session_if_needed(self) -> bool:
        """ตรวจจับ session หมดอายุกลางคันแล้วล็อกอินใหม่ให้อัตโนมัติ"""
        self._check_open()
        if "/login" in self.page.url:
            self._wait_ready()
            return True
        # ลองกลับไปหน้า TRACE INQUIRY หากหลุดไปหน้าอื่น
        if "/traceability/trace" not in self.page.url:
            self.page.goto(self.cfg["trace_url"])
            self._wait_ready()
            return True
        return False

    def _clear_and_fill(self, field: str, number: str) -> None:
        # ลองกดปุ่ม CLEAR ของหน้าเว็บก่อนถ้ามี (ช่วยล้างค่าตัวกรองที่ค้างอยู่)
        try:
            clear_btn = self.page.get_by_role("button", name=re.compile(r"^\s*clear\s*$", re.I)).locator("visible=true")
            if clear_btn.count():
                clear_btn.first.click()
        except Exception:
            pass

        for key, (name, regex) in FIELDS.items():
            box = self.page.get_by_label(regex).locator("visible=true")
            if key == field:
                if not box.count():
                    self._open_inquiry(4_000)
                    box = self.page.get_by_label(regex).locator("visible=true")
                try:
                    box.first.wait_for(timeout=6_000)
                except Exception:
                    raise RuntimeError(f"หาช่อง '{name}' ในหน้าเว็บไม่เจอ") from None
                box.first.scroll_into_view_if_needed()
                box.first.fill(number)
            elif box.count():
                box.first.fill("")

    def _click_row_for_history(self, number: str) -> list[dict]:
        """รอแถวของ serial ใน MUI DataGrid แล้วคลิกช่อง Model เพื่อดึง History S/N"""
        # เลือกแถวที่คอลัมน์ serial ตรงกับ number ก่อน หากไม่มีจึง fallback เป็น has_text
        exact_row = self.page.locator(".MuiDataGrid-row").filter(
            has=self.page.locator("[data-field=serial]", has_text=re.compile(rf"^\s*{re.escape(number)}\s*$"))
        ).locator("visible=true")
        if exact_row.count():
            target_row = exact_row.first
        else:
            target_row = self._visible(self.page.locator(".MuiDataGrid-row", has_text=number))
        target_row.wait_for(timeout=10_000)
        model_cell = target_row.locator("[data-field=model]").first
        model_cell.scroll_into_view_if_needed()
        return self._wait_api(HISTORY, number, lambda: model_cell.click())

    def _search_once(self, number: str, field: str = "serial") -> tuple[list[dict], list[dict]]:
        """ค้นหาหนึ่งครั้ง (ไม่รวม retry loop)"""
        self._check_open()

        def press_search():
            self._clear_and_fill(field, number)
            self._visible(self.page.get_by_role("button", name=re.compile(r"^\s*search\s*$", re.I))).click()

        rows = self._wait_api(INQUIRY, number, press_search)
        if field != "serial":
            found, history = [], []
            sub_serials = list(dict.fromkeys(r.get("serial") for r in rows if r.get("serial")))
            for idx, serial in enumerate(sub_serials):
                _check_stop(self.stop_event)
                if idx > 0 or self.cfg.get("delay_seconds"):
                    _sleep_interruptible(self.cfg.get("delay_seconds", 0.5), self.stop_event)
                r, h = self.search(serial, "serial")
                found += r
                history += h
            return found, history

        for r in rows:
            r["serial"] = r.get("serial") or number
        if not rows:
            return [], []

        history = self._click_row_for_history(number)
        for h in history:
            h["serial"] = h.get("serial") or number
        if not self.headless:
            try:
                self.page.bring_to_front()
            except Exception:
                pass
        return rows, history

    def search(self, number: str, field: str = "serial") -> tuple[list[dict], list[dict]]:
        """ค้นหาพร้อม Auto-Retry และกู้คืน Session อัตโนมัติเมื่อหมดอายุกลางคัน"""
        max_retries = int(self.cfg.get("max_retries", 2))
        backoff = float(self.cfg.get("retry_backoff_seconds", 1.5))
        last_exc: Exception | None = None

        for attempt in range(max_retries + 1):
            self._check_open()
            try:
                return self._search_once(number, field)
            except Abort:
                raise
            except Exception as exc:
                last_exc = exc
                self._check_open()
                # เช็คว่าหลุดไปหน้า login กลางคันหรือไม่
                if self._recover_session_if_needed():
                    self.log(f"กู้คืน session สำเร็จ — ลองค้น {number} ใหม่อีกครั้ง")
                    continue
                if attempt < max_retries:
                    wait = backoff * (attempt + 1)
                    self.log(f"⚠ {number} ลองใหม่ ({attempt + 1}/{max_retries}) ใน {wait:.1f} วิ: {exc}")
                    _sleep_interruptible(wait, self.stop_event)
                    # ลองเปิดแท็บ TRACE INQUIRY ซ้ำเผื่อหน้าค้าง
                    self._open_inquiry(5_000)
        raise RuntimeError(str(last_exc))

    def _wait_api(self, api: str, number: str, action: Callable) -> list[dict]:
        """รัน action แล้วดักรอ response ของ API ที่ตรงกับเลขนี้"""
        want = number.strip().lower()

        def mine(r) -> bool:
            try:
                data = json.loads(r.request.post_data or "{}")
                if not isinstance(data, dict):
                    return False
                return any(isinstance(v, str) and v.strip().lower() == want for v in data.values())
            except (ValueError, AttributeError):
                return False

        with self.page.expect_response(
            lambda r: api in r.url and r.status != 401 and mine(r),
            timeout=self.cfg["timeout_seconds"] * 1000,
        ) as info:
            action()
        resp = info.value
        if not resp.ok:
            raise RuntimeError(f"เว็บตอบกลับ HTTP {resp.status} ({api})")
        return resp.json()


# --------------------------------------------------------------------
# โหมด Mock (ทดสอบได้โดยไม่ต่อระบบโรงงานจริง)
# --------------------------------------------------------------------


def _fetch_mock(number: str, field: str = "serial") -> tuple[list[dict], list[dict]]:
    """ข้อมูลจำลองคงที่ต่อเลขเดิม; รองรับ prefix พิเศษ 'NOTFOUND' สำหรับทดสอบกรณีไม่พบข้อมูล"""
    if str(number).upper().startswith("NOTFOUND"):
        return [], []

    seed = int(hashlib.md5(number.encode()).hexdigest()[:8], 16)
    if field != "serial":
        rows, history = [], []
        for k in range(seed % 3 + 1):
            sub_sn = f"1107{int(hashlib.md5(f'{number}{k}'.encode()).hexdigest()[:12], 16) % 10**14:014d}"
            r, h = _fetch_mock(sub_sn, "serial")
            rows += r
            history += h
        return rows, history

    models = ["01-900480-00-00", "01-900481-00-00", "01-900512-01-00"]

    def make_row(wbs, model, tracking, process, fail, station):
        return {
            "serial": number,
            "wbselem": wbs,
            "model": model,
            "tracking": tracking,
            "process": process,
            "resultDesc": "Fail" if fail else "Pass",
            "stationName": station,
            "lot": datetime.now().strftime("%Y%m%d"),
            "passCount": 1,
            "maxPassCount": 3,
            "failCount": int(fail),
            "maxFailCount": 2,
        }

    rows = []
    for t in range(seed % 2 + 1):
        tracking = f"26{(seed + t * 7919) % 10**8:08d}"
        for p in ["SMTA", "ICT", "FINAL"][: (seed >> t) % 3 + 1]:
            fail = (seed >> (t + len(p))) % 4 == 0
            rows.append(make_row("19005419", models[seed % 3], tracking, p, fail, f"MC-{p}-00{t + 1}"))
    if seed % 3 == 0:
        rows.append(make_row("19005533", "F65496-02", "2609100001", "ICT", False, "ICT_OTHER_06"))

    history = []
    start = datetime(2026, 5, 12, 8, 0)
    for r in rows:
        key = number + r["tracking"] + r["process"]
        digest = hashlib.md5(key.encode()).hexdigest()
        tries = 1 + int(digest[:2], 16) % 3
        symptom = ["SHORT", "OPEN", "MISSING PART"][int(digest[2:4], 16) % 3]
        for k in range(tries):
            result = r["resultDesc"] if k == tries - 1 else "Fail"
            history.append(
                {
                    **r,
                    "id": int(hashlib.md5(f"{key}{k}".encode()).hexdigest()[:12], 16),
                    "resultDesc": result,
                    "errorMsg": symptom if result == "Fail" else "",
                    "createAt": (start + timedelta(hours=5 * len(history))).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                }
            )
    return rows, history


# --------------------------------------------------------------------
# ตัวกรอง WBS และ Session Context Manager
# --------------------------------------------------------------------


def _finish(
    rows: list[dict],
    history: list[dict],
    cfg: dict,
    stop_event: threading.Event | None = None,
) -> tuple[list[dict], list[str], list[dict]]:
    """แปลงแถวดิบ + กรอง WBS + หน่วงเวลาแบบหยุดได้ทันที"""
    _sleep_interruptible(float(cfg.get("delay_seconds") or 0), stop_event)
    records = [_record(r) for r in rows]
    hist = [_history_record(h) for h in history]
    allowed = {str(w) for w in (cfg.get("wbs_filter") or [])}
    if not allowed:
        return records, [], hist
    ok = lambda r: str(r["wbs"]) in allowed
    return (
        [r for r in records if ok(r)],
        [str(r["wbs"]) for r in records if not ok(r)],
        [h for h in hist if ok(h)],
    )


def fetch(
    number: str,
    cfg: dict,
    field: str = "serial",
    stop_event: threading.Event | None = None,
) -> tuple[list[dict], list[str], list[dict]]:
    """ค้นหนึ่งเลขในโหมด mock"""
    _check_stop(stop_event)
    return _finish(*_fetch_mock(number, field), cfg, stop_event=stop_event)


@contextmanager
def open_session(
    cfg: dict,
    log: Callable[[str], None] = print,
    creds: tuple[str, str] | None = None,
    stop_event: threading.Event | None = None,
    profile_dir: Path | None = None,
):
    """เปิดรอบการค้นหา -> ได้ฟังก์ชัน search(number, field) -> (records, skipped, history)"""
    mode = cfg.get("mode", "browser")
    if mode == "mock":
        yield lambda number, field="serial": fetch(number, cfg, field, stop_event=stop_event)
    elif mode == "browser":
        with BrowserSearch(
            cfg, log, creds, stop_event=stop_event, profile_dir=profile_dir
        ) as browser:
            yield lambda number, field="serial": _finish(
                *browser.search(number, field), cfg, stop_event=stop_event
            )
    else:
        raise Abort(f"ไม่รู้จัก mode '{mode}' (ต้องเป็น browser หรือ mock)")
