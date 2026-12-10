"""หน้าจอ สแกนสด & เปิดหน้าเว็บ MES (Live Scan + Visible Chrome Browser)

ยิงบาร์โค้ด / พิมพ์ Serial แล้วกด Enter:
1. เปิดหน้าเว็บ MES Traceability บน Chrome (คงหน้าต่างไว้ 1 หน้าต่าง ใช้ซ้ำได้ทันทีไม่ต้องเปิดใหม่ทุกครั้ง)
2. กรอก Serial กด SEARCH และคลิกเปิด History S/N บนหน้าเว็บให้เห็นอาการเสีย/สถานะทันที
3. แสดงการ์ดสรุป PASS / FAIL / อาการเสีย (Error) และตาราง History S/N ในแอปไปพร้อมกัน
"""

from __future__ import annotations

import queue
import threading
import time
import webbrowser
from datetime import datetime
from typing import Any

import customtkinter as ctk

from core import config, fetcher

FIELD_LABELS = {
    "serial": "Serial",
    "panelSerial": "Panel Serial",
    "serialAssy": "Serial Assembly",
}
LABEL_TO_FIELD = {v: k for k, v in FIELD_LABELS.items()}


class LiveBrowserWorker:
    """เธรดเฉพาะสำหรับควบคุม Chrome หน้าต่างจริง 1 หน้าต่างสำหรับการสแกนสด"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._is_open: bool = False

    @property
    def is_open(self) -> bool:
        return self._is_open

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._loop,
                name="LiveScanBrowserWorker",
                daemon=True,
            )
            self._thread.start()

    def _loop(self) -> None:
        browser_ctx: fetcher.BrowserSearch | None = None
        active_url: str | None = None

        def _close() -> None:
            nonlocal browser_ctx, active_url
            if browser_ctx is not None:
                try:
                    browser_ctx.__exit__(None, None, None)
                except Exception:
                    pass
            browser_ctx = None
            active_url = None
            self._is_open = False

        def _ensure_open(site_cfg: dict[str, Any], creds: tuple[str, str] | None, log_cb) -> fetcher.BrowserSearch:
            nonlocal browser_ctx, active_url
            cfg = dict(site_cfg or fetcher.DEFAULT_CONFIG)
            cfg["headless_search"] = False
            cfg["mode"] = "browser"
            want_url = cfg.get("trace_url", fetcher.DEFAULT_CONFIG["trace_url"])

            # เช็คว่าหน้าต่างเดิมยังเปิดอยู่หรือไม่
            if browser_ctx is not None:
                try:
                    if browser_ctx.page is not None and not browser_ctx.page.is_closed() and active_url == want_url:
                        return browser_ctx
                except Exception:
                    pass
                _close()

            profile = config.local_browser_profile_dir("browser_profile_live_scan")
            ctx = fetcher.BrowserSearch(
                cfg,
                log_cb,
                creds=creds,
                profile_dir=profile,
            )
            ctx.__enter__()
            browser_ctx = ctx
            active_url = want_url
            self._is_open = True
            return browser_ctx

        try:
            while True:
                cmd, payload, reply_q = self._tasks.get()
                if cmd == "shutdown":
                    _close()
                    if reply_q is not None:
                        reply_q.put(("ok", None))
                    return

                if cmd == "close":
                    _close()
                    if reply_q is not None:
                        reply_q.put(("ok", None))
                    continue

                if cmd == "open":
                    site_cfg, creds, log_cb = payload
                    try:
                        ctx = _ensure_open(site_cfg, creds, log_cb)
                        try:
                            ctx.page.bring_to_front()
                        except Exception:
                            pass
                        reply_q.put(("ok", True))
                    except Exception as exc:
                        _close()
                        reply_q.put(("err", exc))
                    continue

                if cmd == "scan":
                    serial, field, site_cfg, creds, bring_front, log_cb = payload
                    try:
                        ctx = _ensure_open(site_cfg, creds, log_cb)
                        raw_rows, raw_hist = ctx.search(serial, field)
                        rows = [fetcher._record(r) for r in raw_rows]
                        history = [fetcher._history_record(h) for h in raw_hist]
                        if bring_front:
                            try:
                                ctx.page.bring_to_front()
                            except Exception:
                                pass
                        reply_q.put(("ok", (rows, history)))
                    except Exception as exc:
                        # ถ้าหน้าต่างถูกปิดหรือ session หลุดให้รีเซ็ตเพื่อให้รอบถัดไปเปิดใหม่ได้สะอาด
                        _close()
                        reply_q.put(("err", exc))
        finally:
            _close()

    def open_browser(self, site_cfg: dict[str, Any], creds: tuple[str, str] | None, log_cb) -> None:
        self._ensure_thread()
        reply_q: queue.Queue = queue.Queue(maxsize=1)
        self._tasks.put(("open", (site_cfg, creds, log_cb), reply_q))
        status, data = reply_q.get(timeout=180)
        if status == "err":
            raise data

    def scan(
        self,
        serial: str,
        field: str,
        site_cfg: dict[str, Any],
        creds: tuple[str, str] | None,
        bring_front: bool,
        log_cb,
    ) -> tuple[list[dict], list[dict]]:
        self._ensure_thread()
        reply_q: queue.Queue = queue.Queue(maxsize=1)
        self._tasks.put(("scan", (serial, field, site_cfg, creds, bring_front, log_cb), reply_q))
        status, data = reply_q.get(timeout=180)
        if status == "err":
            raise data
        return data

    def close_browser(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            return
        reply_q: queue.Queue = queue.Queue(maxsize=1)
        self._tasks.put(("close", None, reply_q))
        try:
            reply_q.get(timeout=5)
        except Exception:
            pass

    def shutdown(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            return
        reply_q: queue.Queue = queue.Queue(maxsize=1)
        self._tasks.put(("shutdown", None, reply_q))
        try:
            reply_q.get(timeout=5)
        except Exception:
            pass


class LiveScanPanel(ctk.CTkFrame):
    """หน้าสแกนสด: ยิงบาร์โค้ดแล้วเปิดหน้าเว็บ MES ดูอาการเสีย + สรุปผลในแอปทันที"""

    def __init__(self, master, app) -> None:
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.worker = LiveBrowserWorker()
        self.busy: bool = False
        self.recent_scans: list[dict[str, Any]] = []
        self.current_serial: str = ""
        self._ui_queue: queue.Queue = queue.Queue()

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        self._build_ui()
        self.after(120, self._drain_ui)

    def _build_ui(self) -> None:
        # 1) ส่วนหัวหน้า + สถานะหน้าต่าง Chrome + ปุ่มเปิด/ปิด Chrome
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        head.grid_columnconfigure(0, weight=1)

        title_col = ctk.CTkFrame(head, fg_color="transparent")
        title_col.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            title_col,
            text="⚡ สแกนสด & เปิดหน้าเว็บ MES ดูอาการ",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).pack(anchor="w")
        ctk.CTkLabel(
            title_col,
            text="ยิงบาร์โค้ดหรือพิมพ์เลขแล้วกด Enter — ระบบจะเปิดหน้าเว็บ MES ค้นหาและคลิกดู History S/N ให้ทันที",
            font=ctk.CTkFont(size=12),
            text_color=("#64748b", "#94a3b8"),
        ).pack(anchor="w", pady=(2, 0))

        head_right = ctk.CTkFrame(head, fg_color="transparent")
        head_right.grid(row=0, column=1, sticky="e")

        self.chrome_status = ctk.CTkLabel(
            head_right,
            text="⚪ Chrome ยังไม่เปิด",
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=("#f1f5f9", "#1e293b"),
            text_color=("#475569", "#94a3b8"),
            corner_radius=10,
            padx=12,
            pady=6,
        )
        self.chrome_status.pack(side="left", padx=(0, 8))

        self.open_chrome_btn = ctk.CTkButton(
            head_right,
            text="🌐 เปิดหน้าเว็บค้างไว้",
            height=34,
            width=148,
            corner_radius=10,
            fg_color=("#ffffff", "#131e33"),
            hover_color=("#e0f2fe", "#1e2e49"),
            text_color=("#0f172a", "#f1f5f9"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_browser_only,
        )
        self.open_chrome_btn.pack(side="left", padx=(0, 6))

        self.close_chrome_btn = ctk.CTkButton(
            head_right,
            text="✖ ปิด Chrome",
            height=34,
            width=102,
            corner_radius=10,
            fg_color=("#fef2f2", "#2b141a"),
            hover_color=("#fee2e2", "#3b1720"),
            text_color=("#dc2626", "#f87171"),
            border_width=1,
            border_color=("#fecaca", "#5b1e28"),
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._close_browser,
        )
        self.close_chrome_btn.pack(side="left")

        # 2) การ์ดช่องยิงบาร์โค้ดสแกนสด
        scan_card = ctk.CTkFrame(
            self,
            corner_radius=16,
            fg_color=("#ffffff", "#131e33"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
        )
        scan_card.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        scan_card.grid_columnconfigure(0, weight=1)

        top_row = ctk.CTkFrame(scan_card, fg_color="transparent")
        top_row.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 10))
        top_row.grid_columnconfigure(0, weight=1)

        self.scan_entry = ctk.CTkEntry(
            top_row,
            height=46,
            corner_radius=12,
            font=ctk.CTkFont(family="Consolas", size=16, weight="bold"),
            placeholder_text="คลิกช่องนี้แล้วยิงบาร์โค้ด / พิมพ์ Serial แล้วกด Enter...",
        )
        self.scan_entry.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.scan_entry.bind("<Return>", lambda _e: self._trigger_scan())
        self.scan_entry.bind("<KP_Enter>", lambda _e: self._trigger_scan())

        self.field_menu = ctk.CTkOptionMenu(
            top_row,
            values=list(FIELD_LABELS.values()),
            width=142,
            height=46,
            corner_radius=12,
            fg_color=("#f1f6fb", "#19263d"),
            button_color=("#0284c7", "#0284c7"),
            button_hover_color=("#0369a1", "#0369a1"),
            text_color=("#0f172a", "#f1f5f9"),
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self.field_menu.set("Serial")
        self.field_menu.grid(row=0, column=1, padx=(0, 10))

        self.scan_btn = ctk.CTkButton(
            top_row,
            text="🔍 ค้นหา & เปิดเว็บ",
            height=46,
            width=165,
            corner_radius=12,
            fg_color="#0284c7",
            hover_color="#0369a1",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._trigger_scan,
        )
        self.scan_btn.grid(row=0, column=2)

        opts_row = ctk.CTkFrame(scan_card, fg_color="transparent")
        opts_row.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 12))

        self.bring_front_var = ctk.BooleanVar(value=True)
        ctk.CTkSwitch(
            opts_row,
            text="🌐 เด้งหน้าต่างเว็บ Chrome ขึ้นมาดูอัตโนมัติหลังสแกน",
            variable=self.bring_front_var,
            font=ctk.CTkFont(size=12, weight="bold"),
            switch_width=38,
            switch_height=20,
            progress_color="#0284c7",
        ).pack(side="left")

        self.status_hint = ctk.CTkLabel(
            opts_row,
            text="พร้อมสแกนบาร์โค้ด",
            font=ctk.CTkFont(size=12),
            text_color=("#64748b", "#94a3b8"),
        )
        self.status_hint.pack(side="right")

        # 3) การ์ดสรุปผลลัพธ์สด (PASS / FAIL / อาการเสีย)
        self.result_card = ctk.CTkFrame(
            self,
            corner_radius=16,
            fg_color=("#ffffff", "#131e33"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
        )
        self.result_card.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        self.result_card.grid_columnconfigure(0, weight=1)

        self.result_accent = ctk.CTkFrame(self.result_card, height=5, corner_radius=4, fg_color="#0284c7")
        self.result_accent.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 0))

        res_head = ctk.CTkFrame(self.result_card, fg_color="transparent")
        res_head.grid(row=1, column=0, sticky="ew", padx=16, pady=(10, 4))
        res_head.grid_columnconfigure(1, weight=1)

        self.verdict_badge = ctk.CTkLabel(
            res_head,
            text="พร้อมสแกน",
            font=ctk.CTkFont(size=15, weight="bold"),
            fg_color=("#e0f2fe", "#162d4c"),
            text_color=("#0369a1", "#38bdf8"),
            corner_radius=10,
            padx=14,
            pady=6,
        )
        self.verdict_badge.grid(row=0, column=0, padx=(0, 12))

        self.serial_title = ctk.CTkLabel(
            res_head,
            text="ยิงบาร์โค้ดเพื่อตรวจเช็กสถานะบอร์ดและเปิดดูบนเว็บ MES",
            font=ctk.CTkFont(family="Consolas", size=18, weight="bold"),
            anchor="w",
        )
        self.serial_title.grid(row=0, column=1, sticky="ew")

        res_actions = ctk.CTkFrame(res_head, fg_color="transparent")
        res_actions.grid(row=0, column=2, sticky="e")

        self.reopen_web_btn = ctk.CTkButton(
            res_actions,
            text="🌐 เปิดดูบนเว็บอีกครั้ง",
            height=32,
            width=145,
            corner_radius=9,
            fg_color=("#e0f2fe", "#162d4c"),
            hover_color=("#bae6fd", "#1e3a5f"),
            text_color=("#0369a1", "#38bdf8"),
            font=ctk.CTkFont(size=12, weight="bold"),
            state="disabled",
            command=self._reopen_current,
        )
        self.reopen_web_btn.pack(side="left", padx=(0, 6))

        self.copy_sn_btn = ctk.CTkButton(
            res_actions,
            text="📋 คัดลอกเลข",
            height=32,
            width=96,
            corner_radius=9,
            fg_color=("#f1f6fb", "#19263d"),
            hover_color=("#e0f2fe", "#223452"),
            text_color=("#334155", "#cbd5e1"),
            font=ctk.CTkFont(size=12),
            state="disabled",
            command=self._copy_current_serial,
        )
        self.copy_sn_btn.pack(side="left")

        self.meta_label = ctk.CTkLabel(
            self.result_card,
            text="Model: -   |   Tracking: -   |   Process ล่าสุด: -   |   Station: -",
            font=ctk.CTkFont(size=13),
            text_color=("#475569", "#cbd5e1"),
            anchor="w",
            justify="left",
        )
        self.meta_label.grid(row=2, column=0, sticky="ew", padx=16, pady=(4, 6))

        self.symptom_box = ctk.CTkLabel(
            self.result_card,
            text="",
            font=ctk.CTkFont(size=14, weight="bold"),
            fg_color=("#f8fafc", "#0f172a"),
            text_color=("#334155", "#cbd5e1"),
            corner_radius=10,
            anchor="w",
            justify="left",
            padx=12,
            pady=8,
            wraplength=860,
        )
        self.symptom_box.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 14))
        self.symptom_box.grid_remove()

        # 4) ด้านล่าง 2 คอลัมน์: ซ้าย History S/N | ขวา รายการที่สแกนสดรอบนี้
        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.grid(row=3, column=0, sticky="nsew")
        bottom.grid_columnconfigure(0, weight=3)
        bottom.grid_columnconfigure(1, weight=2)
        bottom.grid_rowconfigure(0, weight=1)

        # ซ้าย: ตาราง History S/N
        hist_card = ctk.CTkFrame(
            bottom,
            corner_radius=16,
            fg_color=("#ffffff", "#131e33"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
        )
        hist_card.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        hist_card.grid_columnconfigure(0, weight=1)
        hist_card.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            hist_card,
            text="📜 ประวัติการเทส (History S/N)",
            font=ctk.CTkFont(size=14, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))

        self.history_box = ctk.CTkTextbox(
            hist_card,
            font=ctk.CTkFont(family="Consolas", size=12),
            corner_radius=10,
            fg_color=("#f8fafc", "#0b1220"),
            border_width=1,
            border_color=("#e2e8f0", "#1e293b"),
        )
        self.history_box.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self.history_box.insert("end", "ยังไม่มีข้อมูล History — ลองสแกน Serial ด้านบนได้เลย\n")
        self.history_box.configure(state="disabled")

        # ขวา: ประวัติการสแกนสดรอบนี้ (คลิกเปิดดูซ้ำได้)
        recent_card = ctk.CTkFrame(
            bottom,
            corner_radius=16,
            fg_color=("#ffffff", "#131e33"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
        )
        recent_card.grid(row=0, column=1, sticky="nsew")
        recent_card.grid_columnconfigure(0, weight=1)
        recent_card.grid_rowconfigure(1, weight=1)

        recent_head = ctk.CTkFrame(recent_card, fg_color="transparent")
        recent_head.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        recent_head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            recent_head,
            text="🕒 สแกนสดล่าสุด (คลิกเพื่อเปิดดูซ้ำ)",
            font=ctk.CTkFont(size=14, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            recent_head,
            text="ล้างรายการ",
            width=76,
            height=26,
            corner_radius=8,
            fg_color="transparent",
            hover_color=("#fee2e2", "#3b1720"),
            text_color=("#64748b", "#94a3b8"),
            font=ctk.CTkFont(size=11),
            command=self._clear_recent,
        ).grid(row=0, column=1, sticky="e")

        self.recent_scroll = ctk.CTkScrollableFrame(
            recent_card,
            fg_color=("#f8fafc", "#0b1220"),
            corner_radius=10,
        )
        self.recent_scroll.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self.recent_empty = ctk.CTkLabel(
            self.recent_scroll,
            text="ยังไม่มีรายการสแกนสดในรอบนี้",
            font=ctk.CTkFont(size=12),
            text_color=("#64748b", "#94a3b8"),
        )
        self.recent_empty.pack(pady=24)

    def focus_scan(self) -> None:
        self.after(60, lambda: self.scan_entry.focus_set())

    def _set_busy(self, busy: bool, msg: str = "") -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.scan_btn.configure(state=state, text="กำลังเปิดเว็บ..." if busy else "🔍 ค้นหา & เปิดเว็บ")
        self.open_chrome_btn.configure(state=state)
        if msg:
            self.status_hint.configure(text=msg)
        self._update_chrome_badge()

    def _update_chrome_badge(self) -> None:
        if self.busy:
            self.chrome_status.configure(
                text="🔄 กำลังทำงาน...",
                fg_color=("#fef3c7", "#3a2e12"),
                text_color=("#b45309", "#fbbf24"),
            )
        elif self.worker.is_open:
            self.chrome_status.configure(
                text="🟢 Chrome พร้อมใช้งาน",
                fg_color=("#dcfce7", "#143528"),
                text_color=("#15803d", "#4ade80"),
            )
        else:
            self.chrome_status.configure(
                text="⚪ Chrome ยังไม่เปิด",
                fg_color=("#f1f5f9", "#1e293b"),
                text_color=("#475569", "#94a3b8"),
            )

    def _open_browser_only(self) -> None:
        if self.busy:
            return
        site_cfg = dict(self.app.site_cfg or fetcher.DEFAULT_CONFIG)
        if site_cfg.get("mode") == "mock":
            webbrowser.open(site_cfg.get("trace_url", fetcher.DEFAULT_CONFIG["trace_url"]))
            self.status_hint.configure(text="โหมดทดสอบ (Mock) — เปิดลิงก์บนเบราว์เซอร์หลักแล้ว")
            return
        self._set_busy(True, "กำลังเปิดหน้าเว็บ MES บน Chrome...")
        creds = self.app.creds

        def work() -> None:
            try:
                self.worker.open_browser(site_cfg, creds, lambda m: self._ui_queue.put(("hint", m)))
                self._ui_queue.put(("open_ok", None))
            except Exception as exc:
                self._ui_queue.put(("err", str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def _close_browser(self) -> None:
        self.worker.close_browser()
        self._update_chrome_badge()
        self.status_hint.configure(text="ปิดหน้าต่าง Chrome แล้ว")

    def _trigger_scan(self, override_serial: str | None = None, override_field: str | None = None) -> None:
        if self.busy:
            return
        if override_serial is not None:
            serial = override_serial.strip()
        else:
            serial = self.scan_entry.get().strip()
            self.scan_entry.delete(0, "end")
        if not serial:
            self.focus_scan()
            return

        field = override_field or LABEL_TO_FIELD.get(self.field_menu.get(), "serial")
        site_cfg = dict(self.app.site_cfg or fetcher.DEFAULT_CONFIG)
        creds = self.app.creds
        bring_front = bool(self.bring_front_var.get())

        self.current_serial = serial
        self._set_busy(True, f"กำลังค้นหา {serial} และเปิดหน้าเว็บ MES...")
        self.verdict_badge.configure(
            text="🔄 กำลังค้นหา...",
            fg_color=("#fef3c7", "#3a2e12"),
            text_color=("#b45309", "#fbbf24"),
        )
        self.serial_title.configure(text=serial)
        t0 = time.monotonic()

        use_mock = (site_cfg.get("mode") == "mock") and not creds

        def work() -> None:
            try:
                if use_mock:
                    rows, _skipped, history = fetcher.fetch(serial, site_cfg, field)
                    is_mock = True
                else:
                    rows, history = self.worker.scan(
                        serial,
                        field,
                        site_cfg,
                        creds,
                        bring_front,
                        lambda m: self._ui_queue.put(("hint", m)),
                    )
                    is_mock = False
                elapsed = round(time.monotonic() - t0, 2)
                self._ui_queue.put(("scan_ok", (serial, field, rows, history, elapsed, is_mock)))
            except Exception as exc:
                self._ui_queue.put(("err", f"{serial}: {exc}"))

        threading.Thread(target=work, daemon=True).start()

    def _reopen_current(self) -> None:
        if self.current_serial:
            self._trigger_scan(override_serial=self.current_serial)

    def _copy_current_serial(self) -> None:
        if not self.current_serial:
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(self.current_serial)
            self.status_hint.configure(text=f"คัดลอก {self.current_serial} แล้ว")
        except Exception:
            pass

    def _render_result(
        self,
        serial: str,
        field: str,
        rows: list[dict],
        history: list[dict],
        elapsed: float,
        is_mock: bool,
        add_recent: bool = True,
    ) -> None:
        self.current_serial = serial
        self.reopen_web_btn.configure(state="normal")
        self.copy_sn_btn.configure(state="normal")

        has_fail = any(str(r.get("result") or "").lower() == "fail" for r in (rows or history))
        if not rows:
            verdict = "NOT_FOUND"
            badge_text = "⚠ ไม่พบข้อมูล"
            accent = "#f59e0b"
            badge_bg = ("#fef3c7", "#3a2e12")
            badge_fg = ("#b45309", "#fbbf24")
        elif has_fail:
            verdict = "FAIL"
            badge_text = "❌ FAIL"
            accent = "#ef4444"
            badge_bg = ("#fee2e2", "#3b1720")
            badge_fg = ("#dc2626", "#f87171")
        else:
            verdict = "PASS"
            badge_text = "✅ PASS"
            accent = "#10b981"
            badge_bg = ("#dcfce7", "#143528")
            badge_fg = ("#15803d", "#4ade80")

        self.result_accent.configure(fg_color=accent)
        self.verdict_badge.configure(text=badge_text, fg_color=badge_bg, text_color=badge_fg)
        self.serial_title.configure(text=serial)

        latest = rows[-1] if rows else {}
        model = latest.get("model") or "-"
        tracking = latest.get("tracking") or "-"
        proc = latest.get("process") or "-"
        station = latest.get("station") or "-"
        p_cnt = latest.get("pass") or "-"
        f_cnt = latest.get("fail") or "-"
        self.meta_label.configure(
            text=f"Model: {model}   |   Tracking: {tracking}   |   Process ล่าสุด: {proc}   |   Station: {station}   |   Pass: {p_cnt} · Fail: {f_cnt}"
        )

        # รวมอาการเสีย / error message ที่พบ
        symptoms: list[str] = []
        for item in rows:
            err = str(item.get("error") or "").strip()
            if err and err not in symptoms:
                symptoms.append(f"[{item.get('process') or '-'}] {err}")
        for item in history:
            err = str(item.get("symptom") or "").strip()
            if err and str(item.get("result") or "").lower() == "fail":
                line = f"[{item.get('process') or '-'} · {item.get('station') or '-'}] {err}"
                if line not in symptoms:
                    symptoms.append(line)

        if symptoms:
            self.symptom_box.configure(
                text="🚨 อาการเสีย / Error ที่พบ:\n" + "\n".join(symptoms[:5]),
                fg_color=("#fef2f2", "#2b141a"),
                text_color=("#b91c1c", "#fca5a5"),
            )
            self.symptom_box.grid()
        elif not rows:
            self.symptom_box.configure(
                text="ไม่พบข้อมูลเลขนี้ในระบบ MES (ตรวจสอบช่วงวันที่ย้อนหลัง หรือเงื่อนไข WBS)",
                fg_color=("#fffbeb", "#3a2e12"),
                text_color=("#b45309", "#fde68a"),
            )
            self.symptom_box.grid()
        else:
            self.symptom_box.configure(
                text="✅ ไม่พบอาการเสีย — บอร์ดผ่านการตรวจสอบปกติ",
                fg_color=("#ecfdf5", "#143528"),
                text_color=("#15803d", "#86efac"),
            )
            self.symptom_box.grid()

        # เติมตาราง History S/N
        self.history_box.configure(state="normal")
        self.history_box.delete("1.0", "end")
        if history:
            self.history_box.insert(
                "end",
                f"{'เวลา':<20} {'PROCESS':<16} {'RESULT':<8} {'STATION':<18} อาการ / SYMPTOM\n",
            )
            self.history_box.insert("end", "-" * 86 + "\n")
            for h in history:
                at = str(h.get("at") or "-")[:19]
                pr = str(h.get("process") or "-")[:15]
                rs = str(h.get("result") or "-")[:7]
                st = str(h.get("station") or "-")[:17]
                sy = str(h.get("symptom") or "")
                mark = "❌" if rs.lower() == "fail" else "✅"
                self.history_box.insert("end", f"{at:<20} {pr:<16} {mark} {rs:<5} {st:<18} {sy}\n")
        elif rows:
            self.history_box.insert("end", "พบแถวหลักใน Traceability PCBs แต่ไม่มีรายละเอียด History S/N เพิ่มเติม\n")
            for r in rows:
                self.history_box.insert(
                    "end",
                    f"- {r.get('process') or '-'} | {r.get('result') or '-'} | {r.get('station') or '-'} | {r.get('error') or ''}\n",
                )
        else:
            self.history_box.insert("end", f"ไม่พบข้อมูลของ {serial}\n")
        self.history_box.configure(state="disabled")

        mode_note = " (โหมดทดสอบ Mock)" if is_mock else " (เปิดหน้าเว็บ Chrome แล้ว)"
        self.status_hint.configure(text=f"สแกน {serial} เสร็จใน {elapsed} วิ{mode_note}")

        if add_recent:
            entry = {
                "serial": serial,
                "field": field,
                "verdict": verdict,
                "process": proc,
                "symptom": symptoms[0] if symptoms else "",
                "at": datetime.now().strftime("%H:%M:%S"),
                "rows": rows,
                "history": history,
                "is_mock": is_mock,
            }
            self.recent_scans = [x for x in self.recent_scans if x["serial"] != serial]
            self.recent_scans.insert(0, entry)
            self.recent_scans = self.recent_scans[:50]
            self._rebuild_recent_list()

    def _rebuild_recent_list(self) -> None:
        for child in self.recent_scroll.winfo_children():
            child.destroy()
        if not self.recent_scans:
            self.recent_empty = ctk.CTkLabel(
                self.recent_scroll,
                text="ยังไม่มีรายการสแกนสดในรอบนี้",
                font=ctk.CTkFont(size=12),
                text_color=("#64748b", "#94a3b8"),
            )
            self.recent_empty.pack(pady=24)
            return

        for item in self.recent_scans:
            v = item["verdict"]
            icon = "✅" if v == "PASS" else ("❌" if v == "FAIL" else "⚠")
            fg = ("#ffffff", "#131e33")
            hover = ("#e0f2fe", "#1e2e49")
            sub = item["symptom"] or item["process"] or "-"
            btn = ctk.CTkButton(
                self.recent_scroll,
                text=f"{icon}  {item['serial']}   ({item['at']})\n     {sub[:46]}",
                anchor="w",
                height=46,
                corner_radius=10,
                fg_color=fg,
                hover_color=hover,
                text_color=("#0f172a", "#f1f5f9"),
                border_width=1,
                border_color=("#e2e8f0", "#22324d"),
                font=ctk.CTkFont(size=12, weight="bold"),
                command=lambda it=item: self._on_click_recent(it),
            )
            btn.pack(fill="x", pady=3, padx=2)

    def _on_click_recent(self, item: dict[str, Any]) -> None:
        self._render_result(
            item["serial"],
            item["field"],
            item["rows"],
            item["history"],
            0.0,
            item["is_mock"],
            add_recent=False,
        )
        # ถ้าไม่ได้อยู่ในโหมด mock ให้เปิดดูบนหน้าเว็บ Chrome ซ้ำให้อัตโนมัติด้วย
        site_cfg = dict(self.app.site_cfg or fetcher.DEFAULT_CONFIG)
        if site_cfg.get("mode") != "mock" and not self.busy:
            self._trigger_scan(override_serial=item["serial"], override_field=item["field"])

    def _clear_recent(self) -> None:
        self.recent_scans.clear()
        self._rebuild_recent_list()

    def _drain_ui(self) -> None:
        try:
            while True:
                kind, payload = self._ui_queue.get_nowait()
                if kind == "hint":
                    self.status_hint.configure(text=str(payload))
                elif kind == "open_ok":
                    self._set_busy(False, "เปิดหน้าเว็บ MES บน Chrome พร้อมสแกนแล้ว")
                    self.focus_scan()
                elif kind == "scan_ok":
                    serial, field, rows, history, elapsed, is_mock = payload
                    self._set_busy(False)
                    self._render_result(serial, field, rows, history, elapsed, is_mock)
                    self.focus_scan()
                elif kind == "err":
                    self._set_busy(False, f"ผิดพลาด: {payload}")
                    self.verdict_badge.configure(
                        text="❌ ผิดพลาด",
                        fg_color=("#fee2e2", "#3b1720"),
                        text_color=("#dc2626", "#f87171"),
                    )
                    self.symptom_box.configure(
                        text=str(payload),
                        fg_color=("#fef2f2", "#2b141a"),
                        text_color=("#b91c1c", "#fca5a5"),
                    )
                    self.symptom_box.grid()
                    self.focus_scan()
        except queue.Empty:
            pass
        self.after(120, self._drain_ui)

    def shutdown(self) -> None:
        self.worker.shutdown()
