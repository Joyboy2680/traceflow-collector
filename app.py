"""TraceFlow Collector — โปรแกรมดึงและวิเคราะห์ข้อมูล MES Traceability

รัน:  python app.py
"""

from __future__ import annotations

import os
import platform
import queue
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox

try:
    import customtkinter as ctk
except ImportError:
    sys.exit(
        "ยังไม่ได้ติดตั้ง customtkinter\n"
        "รัน:  pip install -r requirements.txt"
    )

from core import APP_NAME, APP_VERSION, config, cred_store, excel_writer, fetcher, txt_reader
from core.auto_siix_ui import AutoSiixPanel
from core.db import Database
from core.embedded_server import EmbeddedMobileServer
from core.live_scan_ui import LiveScanPanel
from core.mobile_server_ui import MobileServerPanel

try:
    from PIL import Image as _PilImage
except ImportError:
    _PilImage = None  # type: ignore[assignment]

PAD = 12


def _resource_path(rel: str) -> Path:
    """หาไฟล์ทรัพยากร (เช่น assets/logo.png) รองรับทั้งตอนรันปกติและแพ็ก .exe (PyInstaller)"""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    p = base / rel
    if p.is_file():
        return p
    return config.APP_DIR / rel


def _load_logo_image(size: int) -> ctk.CTkImage | None:
    if _PilImage is None:
        return None
    path = _resource_path("assets/logo.png")
    if not path.is_file():
        return None
    try:
        im = _PilImage.open(path).convert("RGBA")
        return ctk.CTkImage(light_image=im, dark_image=im, size=(size, size))
    except Exception:
        return None


def _apply_window_icon(win) -> None:
    if platform.system() != "Windows":
        return
    ico = _resource_path("assets/icon.ico")
    if ico.is_file():
        try:
            win.iconbitmap(str(ico))
        except Exception:
            pass
MODE_NAMES = {"browser": "ค้นจริง (Chrome)", "mock": "ทดสอบ (mock)"}
FIELD_NAMES = {k: name for k, (name, _label) in fetcher.FIELDS.items()}
EXPORT_SCOPES = [
    "ไฟล์ .txt นี้",
    "ทั้งหมดใน database",
    "ค้นใน 7 วันล่าสุด",
    "ค้นใน 30 วันล่าสุด",
]
RESEARCH_MODES = {
    "new": "เฉพาะใหม่ / ไม่พบ / ผิดพลาด",
    "fail": "รวมตัวที่เคย Fail",
    "all": "ค้นซ้ำทั้งหมด",
}
ALL_PROCESS = "ไม่เจาะ (ทุก PROCESS)"


def open_in_os(path: str | Path) -> None:
    """เปิดไฟล์หรือโฟลเดอร์ข้ามแพลตฟอร์ม (Windows / macOS / Linux)"""
    target = str(Path(path))
    system = platform.system()
    if system == "Windows":
        os.startfile(target)  # type: ignore[attr-defined]
    elif system == "Darwin":
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])


class LoginWindow(ctk.CTkToplevel):
    """หน้าเข้าสู่ระบบ — รองรับจำ User/Password แบบเข้ารหัส Windows DPAPI"""

    def __init__(self, app: App):
        super().__init__(app)
        self.app = app
        self.result = None
        self.title(f"เข้าสู่ระบบ — {APP_NAME}")
        self.geometry("460x620")
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", app._on_close)
        _apply_window_icon(self)

        box = ctk.CTkFrame(self, fg_color="transparent")
        box.pack(fill="both", expand=True, padx=34, pady=26)

        # ส่วนหัวพร้อมโลโก้ TraceFlow
        head = ctk.CTkFrame(box, fg_color="transparent")
        head.pack(fill="x", pady=(0, 8))
        self._logo = _load_logo_image(54)
        if self._logo is not None:
            ctk.CTkLabel(head, image=self._logo, text="").pack(side="left", padx=(0, 12))
        title_box = ctk.CTkFrame(head, fg_color="transparent")
        title_box.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            title_box,
            text=APP_NAME,
            justify="left",
            font=ctk.CTkFont(size=22, weight="bold"),
        ).pack(anchor="w")
        ctk.CTkLabel(
            title_box,
            text=f"v{APP_VERSION} · MES Traceability & Auto SIIX",
            text_color=("#0284c7", "#38bdf8"),
            font=ctk.CTkFont(size=12, weight="bold"),
        ).pack(anchor="w")

        trace_url = (app.site_cfg or fetcher.DEFAULT_CONFIG).get("trace_url", "")
        ctk.CTkLabel(
            box,
            text=f"เข้าสู่ระบบ MES Traceability\n{trace_url}",
            text_color=("#64748b", "#94a3b8"),
            justify="left",
            font=ctk.CTkFont(size=12),
        ).pack(anchor="w", pady=(6, 18))

        ctk.CTkLabel(box, text="User ID หรือ Email", anchor="w", font=ctk.CTkFont(weight="bold")).pack(fill="x")
        self.user = ctk.CTkEntry(box, height=40, corner_radius=10, placeholder_text="username")
        self.user.pack(fill="x", pady=(4, 12))

        ctk.CTkLabel(box, text="รหัสผ่าน", anchor="w", font=ctk.CTkFont(weight="bold")).pack(fill="x")
        self.pw = ctk.CTkEntry(box, height=40, corner_radius=10, show="•")
        self.pw.pack(fill="x", pady=(4, 8))

        opts_row = ctk.CTkFrame(box, fg_color="transparent")
        opts_row.pack(fill="x", pady=(0, 4))
        self.show_pw = ctk.CTkCheckBox(
            opts_row,
            text="แสดงรหัสผ่าน",
            command=lambda: self.pw.configure(show="" if self.show_pw.get() else "•"),
        )
        self.show_pw.pack(side="left")

        saved = cred_store.load_credentials()
        self.remember_var = ctk.BooleanVar(value=True)
        self.remember_chk = ctk.CTkCheckBox(
            box,
            text="จำชื่อผู้ใช้และรหัสผ่านบนเครื่องนี้ (เข้ารหัสปลอดภัย)",
            variable=self.remember_var,
        )
        self.remember_chk.pack(anchor="w", pady=(4, 0))

        self.clear_saved_btn = ctk.CTkButton(
            box,
            text="ล้างชื่อผู้ใช้และรหัสผ่านที่จำไว้",
            height=26,
            fg_color="transparent",
            text_color=("#dc2626", "#f87171"),
            hover_color=("#fee2e2", "#3b1720"),
            font=ctk.CTkFont(size=11),
            command=self._clear_saved,
        )
        if saved:
            self.clear_saved_btn.pack(anchor="w", pady=(4, 0))

        self.error = ctk.CTkLabel(
            box, text="", text_color=("#dc2626", "#f87171"), wraplength=380, justify="left", anchor="w"
        )
        self.error.pack(fill="x", pady=(10, 4))

        self.btn = ctk.CTkButton(
            box,
            text="เข้าสู่ระบบ",
            height=44,
            corner_radius=12,
            fg_color="#0284c7",
            hover_color="#0369a1",
            command=self._submit,
            font=ctk.CTkFont(size=15, weight="bold"),
        )
        self.btn.pack(fill="x")

        ctk.CTkButton(
            box,
            text="ใช้โหมดทดสอบ (Mock — ไม่ต้องเข้าสู่ระบบ)",
            fg_color="transparent",
            text_color=("#64748b", "#94a3b8"),
            hover_color=("#e0f2fe", "#1e293b"),
            command=lambda: self._done(None, None),
        ).pack(pady=(10, 0))

        ctk.CTkLabel(
            box,
            text="หากติ๊กจำรหัสผ่าน ระบบจะเข้ารหัสด้วย Windows DPAPI ผูกกับบัญชีเครื่องนี้เท่านั้น",
            text_color=("#64748b", "#64748b"),
            font=ctk.CTkFont(size=11),
            wraplength=390,
        ).pack(side="bottom")

        if saved:
            self.user.insert(0, saved[0])
            self.pw.insert(0, saved[1])
        elif app.cfg.get("username"):
            self.user.insert(0, app.cfg["username"])

        self.bind("<Return>", lambda _e: self._submit())
        self.after(200, self._focus)

    def _clear_saved(self) -> None:
        cred_store.clear_credentials()
        self.user.delete(0, "end")
        self.pw.delete(0, "end")
        self.remember_var.set(False)
        self.clear_saved_btn.pack_forget()
        self.error.configure(text="ล้างข้อมูลที่จำไว้เรียบร้อยแล้ว", text_color=("#0284c7", "#38bdf8"))

    def _focus(self) -> None:
        self.lift()
        self.focus_force()
        if self.user.get() and self.pw.get():
            self.btn.focus()
        else:
            (self.pw if self.user.get() else self.user).focus()

    def _submit(self) -> None:
        if str(self.btn.cget("state")) == "disabled":
            return
        user, pw = self.user.get().strip(), self.pw.get()
        if not user or not pw:
            self.error.configure(text="กรอก User ID และรหัสผ่านให้ครบ", text_color=("#dc2626", "#f87171"))
            return
        self.btn.configure(state="disabled", text="กำลังตรวจสอบสิทธิ์...")
        self.error.configure(text="")
        self.result = None
        cfg = self.app.site_cfg or fetcher.DEFAULT_CONFIG

        def work():
            try:
                fetcher.login(user, pw, cfg)
                self.result = (True, "")
            except Exception as exc:
                self.result = (False, str(exc).splitlines()[0][:200])

        threading.Thread(target=work, daemon=True).start()
        self._poll(user, pw)

    def _poll(self, user: str, pw: str) -> None:
        if self.result is None:
            self.after(200, self._poll, user, pw)
            return
        ok, msg = self.result
        if ok:
            if self.remember_var.get():
                try:
                    cred_store.save_credentials(user, pw)
                except Exception:
                    pass
            else:
                cred_store.clear_credentials()
            self._done(user, pw)
        else:
            self.btn.configure(state="normal", text="เข้าสู่ระบบ")
            self.error.configure(text=f"เข้าสู่ระบบไม่สำเร็จ: {msg}", text_color=("#dc2626", "#f87171"))
            self.pw.focus()

    def _done(self, user: str | None, pw: str | None) -> None:
        self.app._on_login(user, pw)
        self.destroy()


class SettingsWindow(ctk.CTkToplevel):
    """หน้าต่างตั้งค่า URL ระบบ MES, WBS, Retry, Timeout และขนาดถาดในแอป"""

    def __init__(self, app: App):
        super().__init__(app)
        self.app = app
        self.title(f"ตั้งค่าระบบ — {APP_NAME}")
        self.geometry("560x560")
        self.resizable(False, False)
        self.transient(app)
        self.grab_set()

        site = dict(app.site_cfg or fetcher.DEFAULT_CONFIG)
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=24, pady=20)
        body.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            body,
            text="ตั้งค่าการเชื่อมต่อและถาดงาน",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 14))

        self.entries: dict[str, ctk.CTkEntry] = {}
        rows = [
            ("trace_url", "URL หน้า Traceability", str(site.get("trace_url", ""))),
            ("wbs_filter", "กรอง WBS (คั่นด้วย , ว่าง=ทั้งหมด)", ", ".join(site.get("wbs_filter") or [])),
            ("days_back", "ค้นย้อนหลัง (วัน)", str(site.get("days_back", 180))),
            ("delay_seconds", "หน่วงเวลาระหว่างรายการ (วินาที)", str(site.get("delay_seconds", 0.5))),
            ("timeout_seconds", "Timeout ต่อคำขอ (วินาที)", str(site.get("timeout_seconds", 30))),
            ("max_retries", "ลองใหม่อัตโนมัติสูงสุด (ครั้ง)", str(site.get("max_retries", 2))),
            ("login_wait_minutes", "เวลารอ Login (นาที)", str(site.get("login_wait_minutes", 5))),
            (
                "tray_sizes",
                "ขนาดถาด (เช่น PCB=24, Radome=18)",
                config.format_tray_sizes_text(app.cfg.get("tray_sizes", config.DEFAULT_TRAY_SIZES)),
            ),
        ]

        for idx, (key, label, value) in enumerate(rows, start=1):
            ctk.CTkLabel(body, text=label, anchor="w").grid(
                row=idx, column=0, sticky="w", pady=6, padx=(0, 12)
            )
            entry = ctk.CTkEntry(body, height=34)
            entry.insert(0, value)
            entry.grid(row=idx, column=1, sticky="ew", pady=6)
            self.entries[key] = entry

        ctk.CTkLabel(
            body,
            text="หมายเหตุ: การตั้งค่า URL / WBS / Retry จะบันทึกไว้ใน site_config.json ในโฟลเดอร์ปลายทาง",
            text_color="#9aa4b2",
            font=ctk.CTkFont(size=11),
            wraplength=500,
            justify="left",
        ).grid(row=len(rows) + 1, column=0, columnspan=2, sticky="w", pady=(10, 16))

        btns = ctk.CTkFrame(body, fg_color="transparent")
        btns.grid(row=len(rows) + 2, column=0, columnspan=2, sticky="e")
        ctk.CTkButton(
            btns, text="ยกเลิก", width=100, fg_color="transparent", border_width=1, command=self.destroy
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            btns, text="บันทึกการตั้งค่า", width=150, fg_color="#2fa572", hover_color="#268a5f", command=self._save
        ).pack(side="left")

    def _save(self) -> None:
        folder = self.app.folder_entry.get().strip()
        if not folder or not Path(folder).is_dir():
            messagebox.showwarning(
                "ยังไม่ได้เลือกโฟลเดอร์",
                "กรุณาเลือกโฟลเดอร์ปลายทางก่อนบันทึกการตั้งค่าเว็บ",
                parent=self,
            )
            return
        try:
            url = self.entries["trace_url"].get().strip()
            if not url.startswith(("http://", "https://")):
                raise ValueError("URL ต้องขึ้นต้นด้วย http:// หรือ https://")
            days_back = max(1, int(self.entries["days_back"].get().strip()))
            delay_seconds = max(0.0, float(self.entries["delay_seconds"].get().strip()))
            timeout_seconds = max(5, int(self.entries["timeout_seconds"].get().strip()))
            max_retries = max(0, int(self.entries["max_retries"].get().strip()))
            login_wait = max(1, int(self.entries["login_wait_minutes"].get().strip()))
            wbs_list = [w.strip() for w in self.entries["wbs_filter"].get().split(",") if w.strip()]
            tray_sizes = config.parse_tray_sizes_text(self.entries["tray_sizes"].get())
        except ValueError as exc:
            messagebox.showerror("ค่าไม่ถูกต้อง", f"ตรวจสอบตัวเลขอีกครั้ง:\n{exc}", parent=self)
            return

        site = dict(self.app.site_cfg or fetcher.DEFAULT_CONFIG)
        site.update(
            trace_url=url,
            wbs_filter=wbs_list,
            days_back=days_back,
            delay_seconds=delay_seconds,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            login_wait_minutes=login_wait,
        )
        fetcher.save_config(folder, site)
        self.app.site_cfg = site
        self.app.cfg["tray_sizes"] = tray_sizes
        self.app._rebuild_tray_switch()
        self.app._save_cfg()
        self.app._show_mode()
        self.app._log("บันทึกการตั้งค่าใหม่เรียบร้อยแล้ว", level="ok")
        self.destroy()


class PasteWindow(ctk.CTkToplevel):
    """หน้าต่างวางรายการ Serial โดยตรง (ไม่ต้องสร้างไฟล์ .txt เอง)"""

    def __init__(self, app: App):
        super().__init__(app)
        self.app = app
        self.title(f"วางรายการ Serial — {APP_NAME}")
        self.geometry("540x440")
        self.transient(app)
        self.grab_set()

        box = ctk.CTkFrame(self, fg_color="transparent")
        box.pack(fill="both", expand=True, padx=20, pady=18)
        ctk.CTkLabel(
            box, text="วางเลข Serial / Panel / Assembly (บรรทัดละ 1 ตัว)", font=ctk.CTkFont(size=15, weight="bold")
        ).pack(anchor="w", pady=(0, 8))

        self.text = ctk.CTkTextbox(box, font=ctk.CTkFont(family="Consolas", size=13))
        self.text.pack(fill="both", expand=True, pady=(0, 12))
        self.text.focus()

        btns = ctk.CTkFrame(box, fg_color="transparent")
        btns.pack(fill="x")
        ctk.CTkButton(
            btns, text="ยกเลิก", width=100, fg_color="transparent", border_width=1, command=self.destroy
        ).pack(side="right", padx=(8, 0))
        ctk.CTkButton(
            btns, text="ใช้งานรายการนี้", width=150, fg_color="#2fa572", hover_color="#268a5f", command=self._apply
        ).pack(side="right")

    def _apply(self) -> None:
        raw = self.text.get("1.0", "end")
        lines, dupes = txt_reader.parse_text_with_stats(raw)
        if not lines:
            messagebox.showwarning("ไม่มีข้อมูล", "กรุณาวางเลขอย่างน้อย 1 บรรทัด", parent=self)
            return
        folder = self.app.folder_entry.get().strip()
        if not folder or not Path(folder).is_dir():
            messagebox.showwarning("ยังไม่ได้เลือกโฟลเดอร์", "กรุณาเลือกโฟลเดอร์ปลายทางก่อน", parent=self)
            return
        now = datetime.now()
        paste_file = Path(folder) / "Paste" / f"{now:%m-%d-%y}" / f"Paste_{now:%Y%m%d_%H%M%S}.txt"
        paste_file.parent.mkdir(parents=True, exist_ok=True)
        paste_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.app.scan_file = None
        self.app.txt_entry.delete(0, "end")
        self.app.txt_entry.insert(0, str(paste_file))
        self.app._save_cfg()
        if dupes:
            self.app._log(f"ตัดรายการซ้ำออก {dupes} บรรทัดจากการวางข้อมูล", level="warn")
        self.app._load_numbers()
        self.destroy()


class App(ctk.CTk):
    def __init__(self, ask_login: bool = True):
        self.cfg = config.load()
        ctk.set_appearance_mode(self.cfg.get("appearance", "dark"))
        ctk.set_default_color_theme("blue")

        super().__init__()
        self.title(f"{APP_NAME} v{APP_VERSION}")
        self.geometry("1280x820")
        self.configure(fg_color=("#f1f6fb", "#0b1220"))
        _apply_window_icon(self)

        self.db: Database | None = None
        self.numbers: list[str] = []
        self.pending: list[str] = []
        self.site_cfg: dict | None = None
        self.events: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.creds: tuple[str, str] | None = None
        self.scan_file: Path | None = None
        self.scanned: list[str] = []
        self.tray_label_map: dict[str, str] = {}
        self.nav_buttons: dict[str, ctk.CTkButton] = {}
        self.active_nav: str = "tracking"
        self.mobile_server = EmbeddedMobileServer()

        self._build()
        self._restore()
        self._fit()
        self.after(100, self._drain)
        if self.cfg.get("mobile_server_autostart", True):
            self.start_mobile_server()
        self.after(600, self._poll_mobile_server)
        if ask_login:
            self.withdraw()
            LoginWindow(self)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _fit(self) -> None:
        self.update_idletasks()
        scale = ctk.ScalingTracker.get_window_scaling(self) or 1
        w = max(int(self.winfo_reqwidth() / scale) + 16, 1180)
        h = max(int(self.winfo_reqheight() / scale), 760)
        w = min(w, int(self.winfo_screenwidth() / scale) - 40)
        self.geometry(f"{w}x{h}")
        self.minsize(min(w, 1080), 680)

    # ---- หน้าตา UI (v2.3 Clean Modern Minimal + Left Sidebar + Built-in Mobile Server) --------

    def _build(self) -> None:
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # ---- แถบเมนูด้านซ้าย (Left Brand Sidebar) --------------------
        sidebar = ctk.CTkFrame(
            self,
            width=252,
            corner_radius=0,
            fg_color=("#ffffff", "#0f172a"),
            border_width=1,
            border_color=("#e2e8f0", "#1e293b"),
        )
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)
        sidebar.grid_columnconfigure(0, weight=1)
        sidebar.grid_rowconfigure(8, weight=1)

        # โลโก้ + ชื่อโปรแกรม
        brand = ctk.CTkFrame(sidebar, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="ew", padx=16, pady=(18, 12))
        self._brand_logo = _load_logo_image(44)
        if self._brand_logo is not None:
            ctk.CTkLabel(brand, image=self._brand_logo, text="").pack(side="left", padx=(0, 11))
        b_text = ctk.CTkFrame(brand, fg_color="transparent")
        b_text.pack(side="left", fill="x", expand=True)
        title_row = ctk.CTkFrame(b_text, fg_color="transparent")
        title_row.pack(anchor="w", fill="x")
        ctk.CTkLabel(
            title_row,
            text="TraceFlow",
            font=ctk.CTkFont(size=18, weight="bold"),
            text_color=("#0f172a", "#f8fafc"),
            anchor="w",
        ).pack(side="left")
        ctk.CTkLabel(
            title_row,
            text=f"v{APP_VERSION}",
            font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=("#e0f2fe", "#162d4c"),
            text_color=("#0369a1", "#38bdf8"),
            corner_radius=6,
            padx=6,
            pady=1,
        ).pack(side="left", padx=(6, 0))
        ctk.CTkLabel(
            b_text,
            text="MES Traceability & Auto SIIX",
            font=ctk.CTkFont(size=11),
            text_color=("#64748b", "#94a3b8"),
            anchor="w",
        ).pack(anchor="w", pady=(1, 0))

        ctk.CTkFrame(sidebar, height=1, fg_color=("#e2e8f0", "#1e293b")).grid(
            row=1, column=0, sticky="ew", padx=16, pady=(0, 10)
        )

        # หมวดที่ 1: Model Tracking
        ctk.CTkLabel(
            sidebar,
            text="ดึงข้อมูลและรายงาน",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=("#64748b", "#64748b"),
            anchor="w",
        ).grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 4))

        nav_group1 = ctk.CTkFrame(sidebar, fg_color="transparent")
        nav_group1.grid(row=3, column=0, sticky="ew", padx=10, pady=(0, 8))
        self._add_nav_btn(nav_group1, "tracking", "🔍  Model Tracking")
        self._add_nav_btn(nav_group1, "livescan", "⚡  สแกนสด (เปิดเว็บ)")

        # หมวดที่ 2: Auto SIIX 4 โหมด (1-Click!)
        ctk.CTkLabel(
            sidebar,
            text="ระบบอัตโนมัติ · AUTO SIIX",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=("#64748b", "#64748b"),
            anchor="w",
        ).grid(row=4, column=0, sticky="ew", padx=18, pady=(6, 4))

        nav_group2 = ctk.CTkFrame(sidebar, fg_color="transparent")
        nav_group2.grid(row=5, column=0, sticky="ew", padx=10, pady=(0, 8))
        self._add_nav_btn(nav_group2, "🏭 Trace Record", "🏭  Trace Record")
        self._add_nav_btn(nav_group2, "🔧 Rework 13 ขั้น", "🔧  Rework 13 ขั้น")
        self._add_nav_btn(nav_group2, "🛠 Cancel SN", "🛠  Cancel SN")
        self._add_nav_btn(nav_group2, "🔬 Trace Analysis", "🔬  Trace Analysis")

        # หมวดที่ 3: เชื่อมต่อมือถือ
        ctk.CTkLabel(
            sidebar,
            text="เชื่อมต่อมือถือ (LAN)",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=("#64748b", "#64748b"),
            anchor="w",
        ).grid(row=6, column=0, sticky="ew", padx=18, pady=(6, 4))

        nav_group3 = ctk.CTkFrame(sidebar, fg_color="transparent")
        nav_group3.grid(row=7, column=0, sticky="new", padx=10)
        self._add_nav_btn(nav_group3, "mobile", "📱  Mobile Server")

        # ส่วนท้ายของ Sidebar: การ์ดสถานะ + บัญชีผู้ใช้ + ตั้งค่า + สลับสี + อยู่บนสุดเสมอ
        side_foot = ctk.CTkFrame(
            sidebar,
            fg_color=("#f8fafc", "#131c31"),
            corner_radius=14,
            border_width=1,
            border_color=("#e2e8f0", "#1e293b"),
        )
        side_foot.grid(row=9, column=0, sticky="ew", padx=12, pady=(8, 14))

        self.mobile_pill_btn = ctk.CTkButton(
            side_foot,
            text="🟡 Mobile Server กำลังเปิด...",
            command=lambda: self._switch_nav("mobile"),
            height=32,
            corner_radius=9,
            anchor="w",
            fg_color=("#fef3c7", "#3a2e12"),
            hover_color=("#fde68a", "#4a3b18"),
            text_color=("#b45309", "#fbbf24"),
            font=ctk.CTkFont(size=11, weight="bold"),
        )
        self.mobile_pill_btn.pack(fill="x", padx=10, pady=(10, 6))

        self.user_btn = ctk.CTkButton(
            side_foot,
            text="👤 ยังไม่ได้เข้าสู่ระบบ",
            command=self._show_login,
            height=34,
            corner_radius=9,
            anchor="w",
            fg_color=("#ffffff", "#1a2640"),
            hover_color=("#e0f2fe", "#223452"),
            text_color=("#0f172a", "#f1f5f9"),
            border_width=1,
            border_color=("#e2e8f0", "#26354f"),
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.user_btn.pack(fill="x", padx=10, pady=(0, 6))

        foot_row = ctk.CTkFrame(side_foot, fg_color="transparent")
        foot_row.pack(fill="x", padx=10, pady=(0, 8))
        foot_row.grid_columnconfigure(0, weight=1)
        foot_row.grid_columnconfigure(1, weight=1)

        ctk.CTkButton(
            foot_row,
            text="⚙ ตั้งค่า",
            height=30,
            corner_radius=9,
            fg_color=("#ffffff", "#1a2640"),
            hover_color=("#e0f2fe", "#223452"),
            text_color=("#334155", "#cbd5e1"),
            border_width=1,
            border_color=("#e2e8f0", "#26354f"),
            font=ctk.CTkFont(size=12),
            command=self._open_settings,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 4))

        self.theme_btn = ctk.CTkButton(
            foot_row,
            text="☀ สว่าง" if self.cfg.get("appearance") == "dark" else "🌙 มืด",
            height=30,
            corner_radius=9,
            fg_color=("#ffffff", "#1a2640"),
            hover_color=("#e0f2fe", "#223452"),
            text_color=("#334155", "#cbd5e1"),
            border_width=1,
            border_color=("#e2e8f0", "#26354f"),
            font=ctk.CTkFont(size=12),
            command=self._toggle_theme,
        )
        self.theme_btn.grid(row=0, column=1, sticky="ew", padx=(4, 0))

        self.ontop_var = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            side_foot,
            text="📌 อยู่บนสุดเสมอ",
            variable=self.ontop_var,
            command=self._apply_ontop,
            font=ctk.CTkFont(size=11),
            switch_width=34,
            switch_height=18,
            progress_color="#0284c7",
        ).pack(anchor="w", padx=12, pady=(0, 10))

        # ---- พื้นที่ทำงานด้านขวา (Main Workspace) ---------------------
        self.tracking_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.tracking_frame.grid(row=0, column=1, sticky="nsew", padx=18, pady=16)
        self.tracking_frame.grid_columnconfigure(0, weight=1)
        self.tracking_frame.grid_rowconfigure(4, weight=1)

        self.auto_panel = AutoSiixPanel(self, self)
        self.auto_panel.grid(row=0, column=1, sticky="nsew", padx=18, pady=16)
        self.auto_panel.grid_remove()

        self.mobile_panel = MobileServerPanel(self, self)
        self.mobile_panel.grid(row=0, column=1, sticky="nsew", padx=18, pady=16)
        self.mobile_panel.grid_remove()

        self.live_scan_panel = LiveScanPanel(self, self)
        self.live_scan_panel.grid(row=0, column=1, sticky="nsew", padx=18, pady=16)
        self.live_scan_panel.grid_remove()

        self.bind("<Escape>", lambda _e: self.auto_panel.stop_emergency())

        # 1) หัวข้อหน้า Model Tracking + ปุ่มลัดโฟลเดอร์/ล้าง DB
        head = ctk.CTkFrame(self.tracking_frame, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        head.grid_columnconfigure(0, weight=1)

        title_col = ctk.CTkFrame(head, fg_color="transparent")
        title_col.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            title_col,
            text="🔍 Model Tracking & รายงาน Excel",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).pack(anchor="w")
        self.mode_label = ctk.CTkLabel(
            title_col, text="", font=ctk.CTkFont(size=12), text_color=("#64748b", "#94a3b8")
        )
        self.mode_label.pack(anchor="w", pady=(2, 0))

        head_btns = ctk.CTkFrame(head, fg_color="transparent")
        head_btns.grid(row=0, column=1, sticky="e")
        ctk.CTkButton(
            head_btns,
            text="📂 เปิดโฟลเดอร์",
            command=self._open_folder,
            height=34,
            width=120,
            corner_radius=10,
            fg_color=("#ffffff", "#131e33"),
            hover_color=("#e0f2fe", "#1e2e49"),
            text_color=("#0f172a", "#f1f5f9"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            head_btns,
            text="🗑 ล้าง database",
            command=self._clear_data,
            height=34,
            width=122,
            corner_radius=10,
            fg_color=("#fef2f2", "#2b141a"),
            hover_color=("#fee2e2", "#3b1720"),
            text_color=("#dc2626", "#f87171"),
            border_width=1,
            border_color=("#fecaca", "#5b1e28"),
        ).pack(side="left")

        # 2) แถบ KPI Dashboard สดในแอป (ขอบสีด้านบนสไตล์ Modern Minimal)
        kpi_bar = ctk.CTkFrame(self.tracking_frame, fg_color="transparent")
        kpi_bar.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        for col in range(4):
            kpi_bar.grid_columnconfigure(col, weight=1, uniform="kpi")

        self.kpi_cards: dict[str, tuple[ctk.CTkLabel, ctk.CTkLabel]] = {}
        kpi_defs = [
            ("serials", "Serial ในชุด", "0", "พร้อมโหลดไฟล์หรือสแกน", "#0284c7"),
            ("fpy", "First Pass Yield", "-", "อัตราผ่านรอบแรก", "#10b981"),
            ("fail", "Serial ที่เคย Fail", "0", "ต้องตรวจสอบ / ค้นซ้ำ", "#ef4444"),
            ("alerts", "Tracking ไม่ตรง / ไม่พบ", "0", "ตรวจจับหลุดชุดอัตโนมัติ", "#f59e0b"),
        ]
        for idx, (key, title, val, sub, accent) in enumerate(kpi_defs):
            card = ctk.CTkFrame(
                kpi_bar,
                corner_radius=14,
                fg_color=("#ffffff", "#131e33"),
                border_width=1,
                border_color=("#dce7f3", "#22324d"),
            )
            card.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 8, 0))
            ctk.CTkFrame(card, height=4, corner_radius=4, fg_color=accent).pack(fill="x", padx=12, pady=(8, 0))
            ctk.CTkLabel(
                card, text=title, font=ctk.CTkFont(size=12, weight="bold"), text_color=("#64748b", "#94a3b8")
            ).pack(anchor="w", padx=14, pady=(6, 0))
            v_lbl = ctk.CTkLabel(card, text=val, font=ctk.CTkFont(size=24, weight="bold"), text_color=accent)
            v_lbl.pack(anchor="w", padx=14)
            s_lbl = ctk.CTkLabel(card, text=sub, font=ctk.CTkFont(size=11), text_color=("#64748b", "#94a3b8"))
            s_lbl.pack(anchor="w", padx=14, pady=(0, 10))
            self.kpi_cards[key] = (v_lbl, s_lbl)

        # 3) กล่องตั้งค่าอินพุตและตัวเลือก
        box = ctk.CTkFrame(
            self.tracking_frame,
            corner_radius=16,
            fg_color=("#ffffff", "#131e33"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
        )
        box.grid(row=2, column=0, sticky="ew")
        box.grid_columnconfigure(1, weight=1)

        # แถวไฟล์ .txt + เลือกไฟล์ + วางเลข
        ctk.CTkLabel(box, text="ไฟล์ .txt", width=124, anchor="w", font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, sticky="w", padx=(14, 0), pady=(14, 0)
        )
        self.txt_entry = ctk.CTkEntry(box, corner_radius=10, placeholder_text="ยังไม่ได้เลือกไฟล์ .txt")
        self.txt_entry.grid(row=0, column=1, sticky="ew", padx=8, pady=(14, 0))
        txt_btns = ctk.CTkFrame(box, fg_color="transparent")
        txt_btns.grid(row=0, column=2, padx=(0, 14), pady=(14, 0))
        ctk.CTkButton(
            txt_btns, text="เลือกไฟล์", width=92, corner_radius=10, fg_color="#0284c7", hover_color="#0369a1", command=self._browse_txt
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            txt_btns,
            text="วางเลข",
            width=74,
            corner_radius=10,
            fg_color=("#f1f6fb", "#19263d"),
            hover_color=("#e0f2fe", "#223452"),
            text_color=("#0f172a", "#f1f5f9"),
            command=self._open_paste,
        ).pack(side="left")

        # แถวสแกนบาร์โค้ด + Undo + เริ่มชุดใหม่
        ctk.CTkLabel(box, text="หรือสแกน", width=124, anchor="w", font=ctk.CTkFont(weight="bold")).grid(
            row=1, column=0, sticky="w", padx=(14, 0), pady=(8, 0)
        )
        self.scan_entry = ctk.CTkEntry(
            box,
            corner_radius=10,
            placeholder_text="คลิกช่องนี้แล้วยิงบาร์โค้ด (Enter) — เก็บลง <โฟลเดอร์ปลายทาง>/Scan/<วันที่>",
        )
        self.scan_entry.grid(row=1, column=1, sticky="ew", padx=8, pady=(8, 0))
        self.scan_entry.bind("<Return>", self._scan)
        scan_btns = ctk.CTkFrame(box, fg_color="transparent")
        scan_btns.grid(row=1, column=2, padx=(0, 14), pady=(8, 0))
        ctk.CTkButton(
            scan_btns,
            text="Undo ล่าสุด",
            width=88,
            corner_radius=10,
            fg_color=("#f1f6fb", "#19263d"),
            hover_color=("#e0f2fe", "#223452"),
            text_color=("#0f172a", "#f1f5f9"),
            command=self._undo_scan,
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            scan_btns, text="ชุดใหม่", width=78, corner_radius=10, fg_color="#0284c7", hover_color="#0369a1", command=self._new_scan
        ).pack(side="left")

        # แถวโฟลเดอร์ปลายทาง
        ctk.CTkLabel(box, text="โฟลเดอร์ปลายทาง", width=124, anchor="w", font=ctk.CTkFont(weight="bold")).grid(
            row=2, column=0, sticky="w", padx=(14, 0), pady=(8, 0)
        )
        self.folder_entry = ctk.CTkEntry(
            box, corner_radius=10, placeholder_text="เลือกโฟลเดอร์สำหรับเก็บ tracking.db และ Excel"
        )
        self.folder_entry.grid(row=2, column=1, sticky="ew", padx=8, pady=(8, 0))
        ctk.CTkButton(
            box,
            text="เลือกโฟลเดอร์",
            width=172,
            corner_radius=10,
            fg_color=("#f1f6fb", "#19263d"),
            hover_color=("#e0f2fe", "#223452"),
            text_color=("#0f172a", "#f1f5f9"),
            command=self._browse_folder,
        ).grid(row=2, column=2, padx=(0, 14), pady=(8, 0))

        # แถวช่องค้นหา + โหมดค้นซ้ำ + Headless
        row3 = ctk.CTkFrame(box, fg_color="transparent")
        row3.grid(row=3, column=0, columnspan=3, sticky="ew", padx=14, pady=(10, 0))
        ctk.CTkLabel(row3, text="ใส่เลขลงช่อง", width=124, anchor="w", font=ctk.CTkFont(weight="bold")).pack(side="left")
        self.field_switch = ctk.CTkSegmentedButton(
            row3,
            values=list(FIELD_NAMES.values()),
            selected_color="#0284c7",
            selected_hover_color="#0369a1",
            command=lambda _v: self._save_cfg(),
        )
        self.field_switch.pack(side="left", padx=8)

        ctk.CTkLabel(row3, text="โหมดค้นซ้ำ").pack(side="left", padx=(14, 6))
        self.research_menu = ctk.CTkOptionMenu(
            row3,
            values=list(RESEARCH_MODES.values()),
            width=205,
            corner_radius=10,
            fg_color=("#f1f6fb", "#19263d"),
            button_color="#0284c7",
            button_hover_color="#0369a1",
            text_color=("#0f172a", "#f1f5f9"),
            command=self._on_research_mode_change,
        )
        self.research_menu.pack(side="left")

        self.headless_var = ctk.BooleanVar(value=bool(self.cfg.get("headless_search", False)))
        self.headless_chk = ctk.CTkCheckBox(
            row3,
            text="ซ่อน Chrome (Headless)",
            variable=self.headless_var,
            command=self._on_headless_toggle,
        )
        self.headless_chk.pack(side="left", padx=(14, 0))

        # แถวโหมด + ถาด + เจาะดู PROCESS
        opts = ctk.CTkFrame(box, fg_color="transparent")
        opts.grid(row=4, column=0, columnspan=3, sticky="w", padx=14, pady=(10, 14))
        ctk.CTkLabel(opts, text="โหมด", width=124, anchor="w", font=ctk.CTkFont(weight="bold")).pack(side="left")
        self.mode_switch = ctk.CTkSegmentedButton(
            opts,
            values=list(MODE_NAMES.values()),
            selected_color="#0284c7",
            selected_hover_color="#0369a1",
            command=self._set_mode,
        )
        self.mode_switch.pack(side="left", padx=8)

        ctk.CTkLabel(opts, text="ถาด").pack(side="left", padx=(14, 0))
        self.tray_holder = ctk.CTkFrame(opts, fg_color="transparent")
        self.tray_holder.pack(side="left", padx=8)
        self.tray_switch: ctk.CTkSegmentedButton | None = None
        self._rebuild_tray_switch()

        ctk.CTkLabel(opts, text="เจาะดู PROCESS").pack(side="left", padx=(14, 0))
        self.process_menu = ctk.CTkOptionMenu(
            opts,
            values=[ALL_PROCESS],
            width=195,
            corner_radius=10,
            fg_color=("#f1f6fb", "#19263d"),
            button_color="#0284c7",
            button_hover_color="#0369a1",
            text_color=("#0f172a", "#f1f5f9"),
            command=lambda _v: self._save_cfg(),
        )
        self.process_menu.pack(side="left", padx=8)

        # 4) แถบปุ่มหลัก
        actions = ctk.CTkFrame(self.tracking_frame, fg_color="transparent")
        actions.grid(row=3, column=0, sticky="ew", pady=10)

        self.btn_run = ctk.CTkButton(
            actions,
            text="▶ เริ่มค้นหา",
            command=self._start,
            height=42,
            width=160,
            corner_radius=12,
            font=ctk.CTkFont(size=15, weight="bold"),
            fg_color="#10b981",
            hover_color="#059669",
        )
        self.btn_run.pack(side="left", padx=(0, 8))

        self.btn_stop = ctk.CTkButton(
            actions,
            text="⏹ หยุด",
            command=self._stop,
            height=42,
            width=92,
            corner_radius=12,
            state="disabled",
            fg_color="#ef4444",
            hover_color="#dc2626",
        )
        self.btn_stop.pack(side="left", padx=(0, 14))

        self.btn_export = ctk.CTkButton(
            actions,
            text="📊 ส่งออก Excel",
            height=42,
            width=142,
            corner_radius=12,
            fg_color="#0284c7",
            hover_color="#0369a1",
            font=ctk.CTkFont(weight="bold"),
            command=lambda: self._export(self.export_scope.get()),
        )
        self.btn_export.pack(side="left", padx=(0, 6))

        self.export_scope = ctk.CTkOptionMenu(
            actions,
            values=EXPORT_SCOPES,
            height=42,
            width=175,
            corner_radius=12,
            fg_color=("#ffffff", "#131e33"),
            button_color="#0284c7",
            button_hover_color="#0369a1",
            text_color=("#0f172a", "#f1f5f9"),
        )
        self.export_scope.pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            actions,
            text="ส่งออก CSV",
            height=42,
            width=102,
            corner_radius=12,
            fg_color=("#ffffff", "#131e33"),
            hover_color=("#e0f2fe", "#1e2e49"),
            text_color=("#0f172a", "#f1f5f9"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
            command=lambda: self._export_csv(self.export_scope.get()),
        ).pack(side="left")

        # 5) แผงกลาง: รายการ Serial + บันทึกการทำงาน (แยกสี)
        mid = ctk.CTkFrame(self.tracking_frame, fg_color="transparent")
        mid.grid(row=4, column=0, sticky="nsew")
        mid.grid_columnconfigure(0, weight=5, uniform="m")
        mid.grid_columnconfigure(1, weight=7, uniform="m")
        mid.grid_rowconfigure(0, weight=1)

        left_card = ctk.CTkFrame(
            mid,
            corner_radius=16,
            fg_color=("#ffffff", "#131e33"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
        )
        left_card.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        left_card.grid_columnconfigure(0, weight=1)
        left_card.grid_rowconfigure(1, weight=1)

        head_left = ctk.CTkFrame(left_card, fg_color="transparent")
        head_left.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 8))
        self.count_label = ctk.CTkLabel(
            head_left, text="เลขที่อ่านได้", anchor="w", font=ctk.CTkFont(size=14, weight="bold")
        )
        self.count_label.pack(side="left")
        ctk.CTkButton(
            head_left,
            text="↻ โหลดใหม่",
            command=self._load_numbers,
            width=84,
            height=28,
            corner_radius=8,
            fg_color=("#f1f6fb", "#19263d"),
            hover_color=("#e0f2fe", "#223452"),
            text_color=("#334155", "#cbd5e1"),
        ).pack(side="right")

        self.list_box = ctk.CTkTextbox(
            left_card,
            corner_radius=12,
            wrap="none",
            fg_color=("#f8fbff", "#0e1728"),
            font=ctk.CTkFont(family="Consolas", size=13),
        )
        self.list_box.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 14))

        right_card = ctk.CTkFrame(
            mid,
            corner_radius=16,
            fg_color=("#ffffff", "#131e33"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
        )
        right_card.grid(row=0, column=1, sticky="nsew")
        right_card.grid_columnconfigure(0, weight=1)
        right_card.grid_rowconfigure(1, weight=1)

        head_right = ctk.CTkFrame(right_card, fg_color="transparent")
        head_right.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 8))
        ctk.CTkLabel(
            head_right, text="บันทึกการทำงานแบบเรียลไทม์", font=ctk.CTkFont(size=14, weight="bold")
        ).pack(side="left")
        ctk.CTkButton(
            head_right,
            text="ล้าง Log",
            width=74,
            height=28,
            corner_radius=8,
            fg_color=("#f1f6fb", "#19263d"),
            hover_color=("#e0f2fe", "#223452"),
            text_color=("#334155", "#cbd5e1"),
            command=lambda: self.log_box.delete("1.0", "end"),
        ).pack(side="right")

        self.log_box = ctk.CTkTextbox(
            right_card,
            corner_radius=12,
            fg_color="#0c1424",
            text_color="#e2e8f0",
            font=ctk.CTkFont(family="Consolas", size=13),
        )
        self.log_box.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 10))
        self.log_box._textbox.tag_config("ok", foreground="#4ade80")
        self.log_box._textbox.tag_config("warn", foreground="#fbbf24")
        self.log_box._textbox.tag_config("err", foreground="#f87171")

        # 6) แถบสถานะด้านล่างในการ์ดขวา
        foot = ctk.CTkFrame(right_card, fg_color="transparent")
        foot.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 14))
        foot.grid_columnconfigure(0, weight=1)
        self.progress = ctk.CTkProgressBar(foot, progress_color="#0284c7", height=8, corner_radius=99)
        self.progress.set(0)
        self.progress.grid(row=0, column=0, sticky="ew", padx=(0, 12))
        self.status = ctk.CTkLabel(foot, text="พร้อมใช้งาน", text_color=("#64748b", "#94a3b8"), font=ctk.CTkFont(size=12))
        self.status.grid(row=0, column=1, sticky="e")

        self._switch_nav("tracking")

    def _add_nav_btn(self, parent, key: str, label: str) -> None:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=2)
        indicator = ctk.CTkFrame(
            row,
            width=4,
            height=22,
            corner_radius=4,
            fg_color="transparent",
        )
        indicator.pack(side="left", padx=(2, 4))
        btn = ctk.CTkButton(
            row,
            text=label,
            height=38,
            corner_radius=10,
            anchor="w",
            font=ctk.CTkFont(size=13, weight="bold"),
            fg_color="transparent",
            hover_color=("#f1f5f9", "#17253e"),
            text_color=("#475569", "#94a3b8"),
            border_width=0,
            border_color=("#bae6fd", "#1e3a5f"),
            command=lambda k=key: self._switch_nav(k),
        )
        btn.pack(side="left", fill="x", expand=True)
        if not hasattr(self, "nav_indicators"):
            self.nav_indicators: dict[str, ctk.CTkFrame] = {}
        self.nav_buttons[key] = btn
        self.nav_indicators[key] = indicator

    def _switch_nav(self, key: str) -> None:
        self.active_nav = key
        for k, btn in self.nav_buttons.items():
            ind = getattr(self, "nav_indicators", {}).get(k)
            if k == key:
                btn.configure(
                    fg_color=("#e0f2fe", "#162d4c"),
                    text_color=("#0369a1", "#38bdf8"),
                    border_width=1,
                )
                if ind is not None:
                    ind.configure(fg_color=("#0284c7", "#38bdf8"))
            else:
                btn.configure(
                    fg_color="transparent",
                    text_color=("#475569", "#94a3b8"),
                    border_width=0,
                )
                if ind is not None:
                    ind.configure(fg_color="transparent")
        self.tracking_frame.grid_remove()
        self.auto_panel.grid_remove()
        self.mobile_panel.grid_remove()
        self.live_scan_panel.grid_remove()
        if key == "tracking":
            self.tracking_frame.grid()
        elif key == "livescan":
            self.live_scan_panel.grid()
            self.live_scan_panel.focus_scan()
        elif key == "mobile":
            self.mobile_panel.refresh_status(self.mobile_server.status())
            self.mobile_panel.grid()
        else:
            self.auto_panel.select_mode(key)
            self.auto_panel.grid()

    def start_mobile_server(self, port: int | None = None, use_https: bool | None = None) -> None:
        """เริ่ม Mobile Server ในตัว (เชื่อมมือถือทันทีผ่าน LAN)"""
        srv_port = int(port if port is not None else self.cfg.get("mobile_server_port", 8000))
        srv_https = bool(use_https if use_https is not None else self.cfg.get("mobile_server_https", True))
        folder = (self.cfg.get("out_folder") or "").strip()
        data_dir = Path(folder) if (folder and Path(folder).is_dir()) else (config.APP_DIR / "mobile_data")
        ok = self.mobile_server.start(
            host="0.0.0.0",
            port=srv_port,
            use_https=srv_https,
            data_dir=data_dir,
            creds=self.creds,
            wait=False,
        )
        st = self.mobile_server.status()
        if ok:
            self._log(f"📱 เปิด Mobile Server ({st['scheme'].upper()}) พร้อมเชื่อมมือถือที่ {st['url']}", level="ok")
        elif st["error"]:
            self._log(f"⚠ Mobile Server: {st['error']}", level="warn")

    def _poll_mobile_server(self) -> None:
        """อัปเดตสถานะ Mobile Server บน Sidebar และหน้าควบคุมแบบไม่หน่วง"""
        st = self.mobile_server.status()
        if st["running"]:
            self.mobile_pill_btn.configure(
                text=f"🟢 มือถือพร้อม :{st['port']} ({st['scheme'].upper()})",
                fg_color=("#dcfce7", "#143528"),
                hover_color=("#bbf7d0", "#1b4735"),
                text_color=("#15803d", "#4ade80"),
            )
        elif st["starting"]:
            self.mobile_pill_btn.configure(
                text="🟡 Mobile Server กำลังเปิด...",
                fg_color=("#fef3c7", "#3a2e12"),
                hover_color=("#fde68a", "#4a3b18"),
                text_color=("#b45309", "#fbbf24"),
            )
        else:
            self.mobile_pill_btn.configure(
                text="🔴 Mobile Server ปิดอยู่",
                fg_color=("#fee2e2", "#3b171b"),
                hover_color=("#fecaca", "#4f1e24"),
                text_color=("#b91c1c", "#f87171"),
            )
        if self.active_nav == "mobile":
            self.mobile_panel.refresh_status(st)
        self.after(1200, self._poll_mobile_server)

    def _apply_ontop(self) -> None:
        try:
            self.attributes("-topmost", bool(self.ontop_var.get()))
        except Exception:
            pass

    # ---- ตัวช่วยจัดการถาด / ธีม / ตั้งค่า -----------------------------

    def _rebuild_tray_switch(self) -> None:
        sizes = config.normalize_tray_sizes(self.cfg.get("tray_sizes"))
        self.tray_label_map = {k: f"{k} ({n})" for k, n in sizes.items()}
        if self.tray_switch is not None:
            self.tray_switch.destroy()
        self.tray_switch = ctk.CTkSegmentedButton(
            self.tray_holder,
            values=list(self.tray_label_map.values()),
            selected_color="#0284c7",
            selected_hover_color="#0369a1",
            command=self._on_tray_change,
        )
        self.tray_switch.pack(side="left")
        selected = self.cfg.get("tray")
        if selected not in self.tray_label_map:
            selected = next(iter(self.tray_label_map))
            self.cfg["tray"] = selected
        self.tray_switch.set(self.tray_label_map[selected])

    def _on_tray_change(self, _value: str) -> None:
        self._save_cfg()
        if self.numbers and self.db:
            self._render_number_list()
            self._refresh_kpis()

    def _on_research_mode_change(self, _value: str) -> None:
        self._save_cfg()
        if self.numbers and self.db:
            self._render_number_list()

    def _on_headless_toggle(self) -> None:
        val = bool(self.headless_var.get())
        self.cfg["headless_search"] = val
        config.save(self.cfg)
        if self.site_cfg and self.folder_entry.get().strip():
            self.site_cfg["headless_search"] = val
            fetcher.save_config(self.folder_entry.get().strip(), self.site_cfg)

    def _toggle_theme(self) -> None:
        new_mode = "dark" if self.cfg.get("appearance", "light") == "light" else "light"
        self.cfg["appearance"] = new_mode
        ctk.set_appearance_mode(new_mode)
        self.theme_btn.configure(text="☀ สว่าง" if new_mode == "dark" else "🌙 มืด")
        config.save(self.cfg)

    def _open_settings(self) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showwarning("กำลังค้นหาอยู่", "กรุณาหยุดหรือรอให้การค้นหาเสร็จก่อนแก้ไขการตั้งค่า")
            return
        SettingsWindow(self)

    def _open_paste(self) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showwarning("กำลังค้นหาอยู่", "รอให้ค้นหาเสร็จก่อน")
            return
        PasteWindow(self)

    def _field(self) -> str:
        return next(k for k, v in FIELD_NAMES.items() if v == self.field_switch.get())

    def _research_mode(self) -> str:
        return next((k for k, v in RESEARCH_MODES.items() if v == self.research_menu.get()), "new")

    def _tray(self) -> str:
        if self.tray_switch is None:
            return "PCB"
        cur = self.tray_switch.get()
        return next((k for k, v in self.tray_label_map.items() if v == cur), next(iter(self.tray_label_map)))

    def _tray_size(self) -> int:
        sizes = config.normalize_tray_sizes(self.cfg.get("tray_sizes"))
        return sizes.get(self._tray(), 24)

    def _process(self) -> str | None:
        p = self.process_menu.get()
        return None if p == ALL_PROCESS else p

    def _refresh_processes(self) -> None:
        names = self.db.processes() if self.db else []
        self.process_menu.configure(values=[ALL_PROCESS, *names])
        want = self.cfg.get("view_process") or ""
        self.process_menu.set(want if want in names else ALL_PROCESS)

    def _refresh_kpis(self) -> None:
        """อัปเดตตัวเลข KPI Dashboard ในหน้าหลัก"""
        if not self.db:
            return
        numbers = self.numbers or None
        records = self.db.results_for(numbers)
        history = self.db.history_for(numbers)
        missing = self.db.missing_details(self.numbers) if self.numbers else []
        trays = self._build_trays(self.numbers) if self.numbers else {}
        kpi = excel_writer.compute_kpis(records, history, missing=missing, trays=trays)

        total_in = len(self.numbers) if self.numbers else kpi["serials"]
        self.kpi_cards["serials"][0].configure(text=f"{kpi['serials']:,}")
        self.kpi_cards["serials"][1].configure(
            text=f"จากไฟล์ {total_in:,} ตัว · {kpi['models']} Model" if self.numbers else f"ทั้งฐานข้อมูล · {kpi['models']} Model"
        )
        self.kpi_cards["fpy"][0].configure(text=f"{kpi['fpy']:.1%}" if kpi["serials"] else "-")
        self.kpi_cards["fpy"][1].configure(text=f"ผ่านรอบแรก {kpi['pass_serials']:,} ตัว")
        self.kpi_cards["fail"][0].configure(text=f"{kpi['fail_serials']:,}")
        self.kpi_cards["fail"][1].configure(text=f"Fail สะสม {kpi['fail_events']:,} ครั้ง")
        alert_total = kpi["odd_count"] + kpi["missing_count"]
        self.kpi_cards["alerts"][0].configure(text=f"{alert_total:,}")
        self.kpi_cards["alerts"][1].configure(
            text=f"หลุดชุด {kpi['odd_count']} · ไม่พบ/ผิดพลาด {kpi['missing_count']}"
        )

    # ---- คืนค่าและบันทึกการตั้งค่า ------------------------------------

    def _restore(self) -> None:
        if self.cfg["txt_file"]:
            self.txt_entry.insert(0, self.cfg["txt_file"])
        self.field_switch.set(FIELD_NAMES.get(self.cfg["search_field"], FIELD_NAMES["serial"]))
        self.research_menu.set(RESEARCH_MODES.get(self.cfg["research_mode"], RESEARCH_MODES["new"]))
        if self.cfg["out_folder"] and Path(self.cfg["out_folder"]).is_dir():
            self.folder_entry.insert(0, self.cfg["out_folder"])
            self._open_db(self.cfg["out_folder"])
        else:
            self._show_mode()

    def _save_cfg(self) -> None:
        self.cfg.update(
            txt_file=self.txt_entry.get(),
            out_folder=self.folder_entry.get(),
            search_field=self._field(),
            tray=self._tray(),
            view_process=self._process() or "",
            research_mode=self._research_mode(),
            headless_search=bool(self.headless_var.get()),
        )
        try:
            config.save(self.cfg)
        except OSError:
            pass

    # ---- เลือกไฟล์ / โฟลเดอร์ / สแกน --------------------------------

    def _browse_txt(self) -> None:
        path = filedialog.askopenfilename(
            title="เลือกไฟล์ .txt",
            filetypes=[("Text files", "*.txt"), ("ทุกไฟล์", "*.*")],
        )
        if path:
            self.scan_file = None
            self.txt_entry.delete(0, "end")
            self.txt_entry.insert(0, path)
            self._save_cfg()
            if self.db:
                self._load_numbers()

    def _new_scan(self) -> None:
        self.scan_file, self.scanned = None, []
        self.scan_entry.focus()
        self._log("เริ่มชุดสแกนใหม่ — ยิงตัวแรกแล้วจะสร้างไฟล์ใหม่ให้")

    def _undo_scan(self) -> None:
        """ลบตัวที่ยิงบาร์โค้ดล่าสุดออกทั้งในหน่วยความจำและไฟล์ Scan"""
        if not self.scan_file or not self.scanned:
            self._log("ไม่มีรายการสแกนล่าสุดให้ยกเลิก", level="warn")
            return
        removed = self.scanned.pop()
        self.scan_file.write_text(
            ("\n".join(self.scanned) + "\n") if self.scanned else "",
            encoding="utf-8",
        )
        self.numbers = list(self.scanned)
        self._redraw_scan_list()
        self._log(f"Undo สแกนล่าสุดออกแล้ว: {removed}", level="warn")

    def _redraw_scan_list(self) -> None:
        self.list_box.delete("1.0", "end")
        size = self._tray_size()
        for idx, val in enumerate(self.scanned, start=1):
            tray, at = excel_writer.slot(idx - 1, size)
            self.list_box.insert("end", f"{idx:>3}  T{tray}-{at:02}  สแกน  {val}\n")
        self.list_box.see("end")
        n = len(self.scanned)
        nxt = excel_writer.slot(n, size)
        self.count_label.configure(text=f"สแกนแล้ว {n} ตัว  ·  ถัดไป TRAY {nxt[0]} ตัวที่ {nxt[1]}")

    def _scan(self, _event=None) -> None:
        value = self.scan_entry.get().strip()
        self.scan_entry.delete(0, "end")
        if not value:
            return
        folder = self.folder_entry.get().strip()
        if not folder or not Path(folder).is_dir():
            messagebox.showwarning("ยังไม่ได้เลือกโฟลเดอร์", "กรุณาเลือกโฟลเดอร์ปลายทางก่อน (ใช้เก็บไฟล์สแกน)")
            return
        if self.scan_file is None:
            now = datetime.now()
            self.scan_file = Path(folder) / "Scan" / f"{now:%m-%d-%y}" / f"Scan_{now:%Y%m%d_%H%M%S}.txt"
            self.scan_file.parent.mkdir(parents=True, exist_ok=True)
            self.scanned = []
            self.txt_entry.delete(0, "end")
            self.txt_entry.insert(0, str(self.scan_file))
            self._save_cfg()
            self.list_box.delete("1.0", "end")
            self._log(f"สร้างไฟล์สแกน: {self.scan_file}", level="ok")
        if value in self.scanned:
            self.bell()
            self._log(
                f"⚠ ยิงซ้ำ (ไม่บันทึก): {value} — อยู่ลำดับที่ {self.scanned.index(value) + 1}",
                level="warn",
            )
            return
        try:
            self.scan_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.scan_file, "a", encoding="utf-8") as f:
                f.write(value + "\n")
        except OSError as exc:
            self._log(f"บันทึกไฟล์สแกนไม่สำเร็จ (ตรวจสอบการเชื่อมต่อโฟลเดอร์ปลายทาง): {exc}", level="err")
            messagebox.showerror(
                "บันทึกไฟล์สแกนไม่สำเร็จ",
                f"ไม่สามารถเขียนไฟล์ลงโฟลเดอร์ปลายทางได้:\n{self.scan_file}\n\nกรุณาเลือกโฟลเดอร์ปลายทางบนเครื่อง (เช่น C:\\) หรือเชื่อมต่อ Network Share",
            )
            return
        self.scanned.append(value)
        self.numbers = list(self.scanned)
        self._redraw_scan_list()

    def _browse_folder(self) -> None:
        path = filedialog.askdirectory(title="เลือกโฟลเดอร์ปลายทาง")
        if path:
            self.folder_entry.delete(0, "end")
            self.folder_entry.insert(0, path)
            self._open_db(path)
            self._save_cfg()

    def _open_db(self, folder: str) -> None:
        if self.db:
            self.db.close()
        self.db = Database(folder)
        self.site_cfg, cfg_path = fetcher.load_config(folder)
        self.headless_var.set(bool(self.site_cfg.get("headless_search", self.cfg.get("headless_search", False))))
        s = self.db.stats()
        self._log(f"เปิดฐานข้อมูล: {self.db.path}")
        self._log(
            f"ประวัติเดิม: สำเร็จ {s['searched']:,} · ไม่พบ {s['not_found']:,} · ผิดพลาด {s['errors']:,} · "
            f"{s['trackings']:,} tracking · {s['models']:,} model"
        )
        self._log(f"ไฟล์ตั้งค่าเว็บ: {cfg_path}")
        moved = excel_writer.tidy(folder)
        if moved:
            self._log(f"จัดระเบียบไฟล์เก่าเข้าโฟลเดอร์ตามวันแล้ว {moved} ไฟล์", level="ok")
        self._refresh_processes()
        self._show_mode()
        self._refresh_kpis()

    # ---- Login / Mode / Clear ---------------------------------------

    def _show_login(self) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showwarning("กำลังค้นหาอยู่", "รอให้ค้นหาเสร็จหรือกดหยุดก่อนเปลี่ยนผู้ใช้")
            return
        self.withdraw()
        LoginWindow(self)

    def _on_login(self, user: str | None, pw: str | None) -> None:
        self.creds = (user, pw) if user and pw else None
        self.mobile_server.sync_creds(user, pw)
        if user:
            self.cfg["username"] = user
            try:
                config.save(self.cfg)
            except OSError:
                pass
            short = user if len(user) <= 13 else user[:12] + "…"
            self.user_btn.configure(text=f"👤 {short} · เปลี่ยน")
            self._log(f"เข้าสู่ระบบแล้ว: {user} (ซิงก์ไปยัง Mobile Server เรียบร้อย)", level="ok")
        else:
            self.user_btn.configure(text="🧪 โหมดทดสอบ · ล็อกอิน")
            if self.site_cfg:
                self._set_mode(MODE_NAMES["mock"])
        self.deiconify()
        self.lift()

    def _set_mode(self, label: str) -> None:
        if not self.site_cfg:
            messagebox.showwarning("ยังไม่ได้เลือกโฟลเดอร์", "กรุณาเลือกโฟลเดอร์ปลายทางก่อน")
            self.mode_switch.set("")
            return
        self.site_cfg["mode"] = next(k for k, v in MODE_NAMES.items() if v == label)
        fetcher.save_config(self.folder_entry.get(), self.site_cfg)
        self._show_mode()

    def _show_mode(self) -> None:
        mode = (self.site_cfg or {}).get("mode", "-")
        if mode in MODE_NAMES:
            self.mode_switch.set(MODE_NAMES[mode])
        wbs = ", ".join(map(str, (self.site_cfg or {}).get("wbs_filter") or [])) or "ทั้งหมด"
        url = (self.site_cfg or {}).get("trace_url", "-")
        note = "⚠ ข้อมูลจำลอง (Mock)" if mode == "mock" else url
        self.mode_label.configure(text=f"{MODE_NAMES.get(mode, '-')}  ·  WBS: {wbs}  ·  {note}")

    def _clear_data(self) -> None:
        folder = self.folder_entry.get().strip()
        if not self.db or not folder:
            return
        if self.worker and self.worker.is_alive():
            messagebox.showwarning("กำลังค้นหาอยู่", "รอให้ค้นหาเสร็จก่อนค่อยล้างข้อมูล")
            return
        choice = messagebox.askyesnocancel(
            "ล้าง database",
            "ต้องการสำรองข้อมูล (Backup) เก็บไว้ในโฟลเดอร์ Backups ก่อนลบ tracking.db ไหม?\n\n"
            "• ใช่ (Yes) = สำรองข้อมูลก่อนแล้วล้าง\n"
            "• ไม่ (No) = ล้างทันทีโดยไม่สำรอง\n"
            "• ยกเลิก (Cancel) = ไม่ลบ\n\n"
            "(ไฟล์ Excel ที่ส่งออกไว้จะไม่ถูกลบ)",
        )
        if choice is None:
            return
        if choice is True:
            try:
                bak = self.db.backup()
                self._log(f"สำรองฐานข้อมูลไว้ที่: {bak}", level="ok")
            except Exception as exc:
                messagebox.showerror("สำรองไม่สำเร็จ", f"ยกเลิกการล้างข้อมูล:\n{exc}")
                return
        self.db.close()
        try:
            (Path(folder) / "tracking.db").unlink(missing_ok=True)
        except PermissionError as exc:
            messagebox.showerror("ลบไม่ได้", f"ปิดโปรแกรมอื่นที่เปิดไฟล์นี้อยู่ก่อน:\n{exc}")
        self.db = None
        self._open_db(folder)
        self.numbers, self.pending = [], []
        self.list_box.delete("1.0", "end")
        self.count_label.configure(text="เลขที่อ่านได้")
        self.progress.set(0)
        self._log("ล้าง database เรียบร้อยแล้ว (ไฟล์ Excel ที่ส่งออกไว้ยังอยู่ครบ)", level="warn")
        self.status.configure(text="ล้าง database แล้ว")

    def _open_folder(self) -> None:
        folder = self.folder_entry.get().strip()
        if folder and Path(folder).is_dir():
            open_in_os(folder)

    # ---- ขั้นตอนที่ 1: โหลดรายการเลข --------------------------------

    def _render_number_list(self) -> None:
        if not self.db or not self.numbers:
            return
        mode = self._research_mode()
        self.pending = self.db.pending_for(self.numbers, mode=mode)
        pending_set = set(self.pending)
        statuses = self.db.statuses_for(self.numbers)
        failed_set = self.db.failed_queries(self.numbers)

        self.list_box.delete("1.0", "end")
        size = self._tray_size()
        for i, n in enumerate(self.numbers, start=1):
            st = (statuses.get(n) or {}).get("status", "pending")
            if n in failed_set:
                tag = "Fail*" if n in pending_set else "Fail "
            elif st == "done":
                tag = "ซ้ำ* " if n in pending_set else "เดิม "
            elif st == "not_found":
                tag = "ไม่พบ"
            elif st == "error":
                tag = "พลาด "
            else:
                tag = "ใหม่ "
            tray, at = excel_writer.slot(i - 1, size)
            self.list_box.insert("end", f"{i:>3}  T{tray}-{at:02}  [{tag}]  {n}\n")

        cached = len(self.numbers) - len(self.pending)
        self.count_label.configure(
            text=f"ทั้งหมด {len(self.numbers)}  ·  จะค้น {len(self.pending)}  ·  ใช้ข้อมูลเดิม {cached}"
        )

    def _load_numbers(self) -> bool:
        path = self.txt_entry.get().strip()
        if not path or not Path(path).is_file():
            messagebox.showwarning("ยังไม่ได้เลือกไฟล์", "กรุณาเลือกไฟล์ .txt หรือกด 'วางเลข' ก่อน")
            return False
        if not self.db:
            messagebox.showwarning("ยังไม่ได้เลือกโฟลเดอร์", "กรุณาเลือกโฟลเดอร์ปลายทางก่อน")
            return False

        self.numbers, dupes = txt_reader.parse_lines_with_stats(path)
        if not self.numbers:
            self._log("ไม่พบเลขในไฟล์ — กรุณาใส่บรรทัดละ 1 ตัว", level="warn")
            return False

        self.db.register(self.numbers)
        self._render_number_list()
        self._refresh_kpis()
        extra_dup = f" (ตัดซ้ำ {dupes} บรรทัด)" if dupes else ""
        self._log(
            f"อ่านไฟล์สำเร็จ: {len(self.numbers)} เลข{extra_dup} · จะค้น {len(self.pending)} · ช่อง {self.field_switch.get()}"
        )
        self._save_cfg()
        return True

    # ---- ขั้นตอนที่ 2: ค้นหา + หยุดฉุกเฉิน ----------------------------

    def _start(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        if not self._load_numbers():
            return
        if not self.pending:
            self._log("ทุกเลขมีข้อมูลครบแล้ว — ส่งออกรายงานจาก database ทันที", level="ok")
            self._export()
            return

        self.stop_event.clear()
        self.field = self._field()
        self.btn_run.configure(state="disabled", text=f"กำลังค้น 0/{len(self.pending)}")
        self.btn_stop.configure(state="normal", text="⏹ หยุด")
        self.status.configure(text=f"ทำไปแล้ว 0 จากทั้งหมด {len(self.pending)} ตัว")
        self.progress.set(0)
        self.worker = threading.Thread(target=self._run_search, daemon=True)
        self.worker.start()

    def _stop(self) -> None:
        if self.worker and self.worker.is_alive():
            self.stop_event.set()
            self.btn_stop.configure(state="disabled", text="กำลังหยุด...")
            self._log("กำลังหยุดการค้นหา... (ข้อมูลที่ดึงไปแล้วจะถูกบันทึกไว้ครบ)", level="warn")

    def _run_search(self) -> None:
        total = len(self.pending)
        log = lambda m, lvl="info": self.events.put(("log", (m, lvl)))
        site_cfg = dict(self.site_cfg or fetcher.DEFAULT_CONFIG)
        site_cfg["headless_search"] = bool(self.headless_var.get())

        if site_cfg.get("mode") == "mock":
            log("⚠ โหมดทดสอบ (Mock) — ข้อมูลจำลองไม่ใช่ข้อมูลจริงจากระบบโรงงาน", "warn")
        else:
            mode_txt = "แบบซ่อนหน้าต่าง (Headless)" if site_cfg["headless_search"] else "แบบเปิดหน้าต่าง"
            log(f"กำลังเปิด Google Chrome {mode_txt}...")

        ok = not_found = failed = rows = 0
        cancelled = False
        try:
            with fetcher.open_session(site_cfg, lambda m: log(m, "info"), self.creds, stop_event=self.stop_event) as search:
                for i, number in enumerate(self.pending, start=1):
                    if self.stop_event.is_set():
                        cancelled = True
                        break
                    try:
                        records, skipped, history = search(number, self.field)
                        if records:
                            serials = self.db.save_search_result(number, records, history)
                            ok += 1
                            rows += len(records)
                            trackings = len({r["tracking"] for r in records})
                            found = f"{len(serials)} serial · " if self.field != "serial" else ""
                            msg = (
                                f"[{i}/{total}] {number} -> {found}{trackings} tracking · "
                                f"{len(records)} process · history {len(history)} ครั้ง"
                            )
                            if skipped:
                                msg += f" (ข้าม WBS: {', '.join(sorted(set(skipped)))})"
                            log(msg, "ok")
                        else:
                            not_found += 1
                            note = (
                                f"ข้ามทั้งหมดเพราะ WBS ({', '.join(sorted(set(skipped)))})"
                                if skipped
                                else "ไม่พบข้อมูลในระบบในช่วงวันที่ที่กำหนด"
                            )
                            self.db.mark(number, "not_found", 0, note)
                            log(f"[{i}/{total}] {number} -> ไม่พบข้อมูล ({note})", "warn")
                    except fetcher.Cancelled:
                        cancelled = True
                        break
                    except fetcher.Abort:
                        raise
                    except Exception as exc:
                        failed += 1
                        self.db.mark(number, "error", 0, str(exc))
                        log(f"[{i}/{total}] {number} -> ผิดพลาด: {exc}", "err")
                    self.events.put(("progress", (i, total)))
        except fetcher.Cancelled:
            cancelled = True
        except Exception as exc:
            log(f"หยุดค้นหาเนื่องจากข้อผิดพลาด: {exc}", "err")

        prefix = "หยุดค้นหากลางคัน" if cancelled else "ค้นหาเสร็จสิ้น"
        summary = f"{prefix}: สำเร็จ {ok} · ไม่พบ {not_found} · ผิดพลาด {failed} · ได้ {rows} process"
        self.events.put(("done", (summary, cancelled, ok > 0)))

    # ---- ขั้นตอนที่ 3: ส่งออก Excel / CSV -----------------------------

    def _build_trays(self, numbers: list[str] | None) -> dict[str, tuple[int, int]]:
        if not numbers or not self.db:
            return {}
        by_query = self.db.lookup_map(numbers)
        size = self._tray_size()
        trays: dict[str, tuple[int, int]] = {}
        for i, n in enumerate(numbers):
            pos = excel_writer.slot(i, size)
            trays.setdefault(n, pos)
            for sn in by_query.get(n, [n]):
                trays.setdefault(sn, pos)
        return trays

    def _resolve_scope(self, scope: str):
        if scope == EXPORT_SCOPES[0]:
            if not self.numbers:
                messagebox.showinfo(
                    "ยังไม่ได้โหลดไฟล์",
                    "กรุณาเลือกไฟล์ .txt หรือกด 'วางเลข' ก่อน",
                )
                return None
            return self.numbers, self.field_switch.get().replace(" ", "")
        if scope == "ทั้งหมดใน database":
            return None, "ทั้งหมด"
        days = int(re.search(r"\d+", scope).group())
        nums = self.db.numbers_since(days)
        if not nums:
            messagebox.showinfo("ไม่มีข้อมูล", f"ไม่มีเลขที่ค้นสำเร็จใน {days} วันล่าสุด")
            return None
        return nums, f"ย้อนหลัง{days}วัน"

    def _export_csv(self, scope: str = EXPORT_SCOPES[0]) -> None:
        if not self.db:
            messagebox.showwarning("ยังไม่ได้เลือกโฟลเดอร์", "กรุณาเลือกโฟลเดอร์ปลายทางก่อน")
            return
        resolved = self._resolve_scope(scope)
        if resolved is None:
            return
        numbers, label = resolved
        records = self.db.results_for(numbers)
        if not records:
            messagebox.showinfo("ไม่มีข้อมูล", "ยังไม่มีผลลัพธ์ให้ส่งออก CSV")
            return
        trays = self._build_trays(numbers) if scope == EXPORT_SCOPES[0] else {}
        path = excel_writer.export_path(self.folder_entry.get(), label, suffix=".csv")
        excel_writer.write_csv(path, records, trays=trays)
        self._log(f"ส่งออก CSV แล้ว: {path}", level="ok")
        if messagebox.askyesno("ส่งออก CSV แล้ว", f"บันทึกที่:\n{path}\n\nเปิดไฟล์เลยไหม?", parent=self):
            open_in_os(path)

    def _export(self, scope: str = EXPORT_SCOPES[0]) -> None:
        if not self.db:
            messagebox.showwarning("ยังไม่ได้เลือกโฟลเดอร์", "กรุณาเลือกโฟลเดอร์ปลายทางก่อน")
            return
        resolved = self._resolve_scope(scope)
        if resolved is None:
            return
        numbers, label = resolved
        records = self.db.results_for(numbers)
        missing = self.db.missing_details(numbers) if scope == EXPORT_SCOPES[0] and numbers else []
        if not records and not missing:
            messagebox.showinfo("ไม่มีข้อมูล", "ยังไม่มีผลลัพธ์ให้ส่งออก — ลองกดเริ่มค้นหาก่อน")
            return

        in_db = {r["number"] for r in records}
        by_query = self.db.lookup_map(numbers) if numbers else {}
        ordered = [sn for n in (numbers or []) for sn in by_query.get(n, [n]) if sn in in_db]
        sn_list = list(dict.fromkeys([*ordered, *(r["number"] for r in records)]))
        trays = self._build_trays(numbers) if scope == EXPORT_SCOPES[0] else {}
        process = self._process()

        path = excel_writer.export_path(self.folder_entry.get(), label)
        excel_writer.write(
            path,
            records,
            self.db.history_for(numbers),
            title=f"{scope} · {label}",
            order=sn_list,
            trays=trays,
            process=process,
            missing=missing,
        )
        sn_path = path.with_name(path.stem + "_Serial.txt")
        sn_path.write_text("\n".join(sn_list), encoding="utf-8")
        serials = len(sn_list)
        self._log(f"ส่งออก Excel แล้ว: {path} ({serials} serial · {len(records)} process)", level="ok")
        self._log(f"ไฟล์ serial คู่กัน: {sn_path}")
        self.status.configure(text=f"ส่งออก Excel เรียบร้อย: {path.name}")

        note = f"\nเจาะดู PROCESS: {process} (ชีทเดียว ตามลำดับที่สแกน)" if process else ""
        if missing:
            note += f"\n⚠ ไม่พบข้อมูล/ผิดพลาด {len(missing)} ตัว (ดูรายละเอียดในชีทสรุป/ชีทไม่พบข้อมูล)"
        if trays and records:
            main, odd = excel_writer.odd_tracking(records)
            if odd:
                where = sorted((trays.get(sn, (0, 0)), sn, ", ".join(t)) for sn, t in odd.items())
                self._log(f"⚠ TRACKING ไม่ตรง {len(odd)} ตัว (TRACKING หลัก {main}):", level="warn")
                for (tray, at), sn, t in where:
                    self._log(f"    TRAY {tray} ตัวที่ {at}  {sn}  TRACKING {t}", level="warn")
                note += (
                    f"\n\n⚠ TRACKING ไม่ตรง {len(odd)} ตัว (หลัก {main}):\n"
                    + "\n".join(f"TRAY {tray} ตัวที่ {at} · {sn}" for (tray, at), sn, _ in where[:10])
                    + ("\n... ดูครบในชีทสรุป" if len(odd) > 10 else "")
                )

        self.deiconify()
        self.lift()
        self.focus_force()
        if messagebox.askyesno(
            "ส่งออกแล้ว",
            f"บันทึกที่:\n{path}\n{sn_path.name} (serial อย่างเดียว {serials} ตัว)"
            f"\n\n{serials} serial · {len(records)} process{note}\n\nเปิดไฟล์ Excel เลยไหม?",
            parent=self,
        ):
            open_in_os(path)

    # ---- Event Queue จาก Worker Thread ------------------------------

    def _drain(self) -> None:
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                msg, lvl = payload
                self._log(msg, level=lvl)
            elif kind == "progress":
                done, total = payload
                self.progress.set(done / total)
                self.btn_run.configure(text=f"กำลังค้น {done}/{total}")
                self.status.configure(
                    text=f"ทำไปแล้ว {done}/{total} ตัว ({done / total:.0%}) · เหลือ {total - done}"
                )
            elif kind == "done":
                summary, cancelled, has_new = payload
                self._log(summary, level="warn" if cancelled else "ok")
                self.status.configure(text=summary)
                self.btn_run.configure(state="normal", text="▶ เริ่มค้นหา")
                self.btn_stop.configure(state="disabled", text="⏹ หยุด")
                self._refresh_processes()
                self._render_number_list()
                self._refresh_kpis()
                if not cancelled or (has_new and messagebox.askyesno("หยุดค้นหาแล้ว", "ต้องการส่งออกข้อมูลที่ดึงมาได้แล้วเป็น Excel เลยไหม?")):
                    self._export()
        self.after(100, self._drain)

    def _log(self, message: str, level: str = "info") -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {message}\n"
        if level in ("ok", "warn", "err"):
            self.log_box._textbox.insert("end", line, level)
        else:
            self.log_box.insert("end", line)
        self.log_box.see("end")

    def _on_close(self) -> None:
        self.stop_event.set()
        if hasattr(self, "auto_panel"):
            self.auto_panel.stop_emergency()
        if hasattr(self, "live_scan_panel"):
            self.live_scan_panel.shutdown()
        if hasattr(self, "mobile_server"):
            self.mobile_server.stop(timeout=2.0)
        self._save_cfg()
        if self.db:
            self.db.close()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
