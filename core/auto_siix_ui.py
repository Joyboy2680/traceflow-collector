"""หน้าตา GUI ของ Auto SIIX (เทียบเท่า AutoSIIXTool v40 web ครบทั้ง 4 งาน)

ฝังเป็นหน้าแท็บภายใน TraceFlow Collector (app.py) เพื่อใช้งานร่วมกับ Login / โฟลเดอร์ปลายทางเดียวกัน:
- 🏭 Production — Trace Record (สแกน Tracking -> เลือกหลายไฟล์ .txt -> รัน + รอบ 2 + ตรวจซ้ำ Excel)
- 🏭 Production — Trace Analysis / Rework 13 ขั้น (Analyze Fail -> Create Rework -> Pass ทุกแถว)
- 🛠 Engineer   — Cancel SN (โหลดไฟล์ / สแกนมือ -> Cancel Single/Cascade -> ลอง process ถัดไป)
- 🛠 Engineer   — Trace Analysis (ค้น -> ดินสอ -> Update)
"""

from __future__ import annotations

import os
import queue
import threading
import time
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk
from urllib.parse import urlsplit

import customtkinter as ctk

from core import auto_siix

PAD = 10


def _base_origin(site_cfg: dict | None) -> str:
    url = (site_cfg or {}).get("trace_url") or auto_siix.DEFAULT_BASE_URL
    parts = urlsplit(url)
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return auto_siix.DEFAULT_BASE_URL


class AutoSiixPanel(ctk.CTkFrame):
    """แผงควบคุม Auto SIIX ครบ 4 โหมด พร้อม Log สีแบบเรียลไทม์และปุ่มหยุด 2 ระดับ"""

    def __init__(self, master, app):
        super().__init__(master, fg_color="transparent")
        self.app = app
        self.flags = auto_siix.AutoStopFlags()
        self.events: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.running = False

        # คิวงาน Production — Trace Record
        self.prod_jobs: list[dict] = []
        self._job_seq = 0
        self._track_after = None

        # รายการ Serial ของ Engineer — Cancel SN
        self.cancel_serials: list[str] = []

        # รายการ Serial ของ Trace Analysis (ใช้ร่วมกันทั้ง Engineer และ Production Rework)
        self.ana_serials: list[str] = []

        self._build()
        self.after(100, self._drain)

    def _log_dir(self) -> Path:
        folder = self.app.folder_entry.get().strip()
        base = Path(folder) if folder and Path(folder).is_dir() else Path.cwd()
        return base / "log"

    def _is_mock(self) -> bool:
        return (self.app.site_cfg or {}).get("mode") == "mock"

    def _make_web(self, log_fn):
        if self._is_mock():
            return auto_siix.MockAutoSiixWeb(log=log_fn, flags=self.flags)
        return auto_siix.AutoSiixWeb(
            base_url=_base_origin(self.app.site_cfg),
            log=log_fn,
            log_dir=self._log_dir(),
            flags=self.flags,
            creds=self.app.creds,
            headless=bool(self.app.headless_var.get()),
        )

    # ---- สร้างหน้าตา UI ----------------------------------------------

    MODE_META = {
        "🏭 Trace Record": (
            "🏭 Production — Trace Record",
            "ยิง Tracking → คิวหลายไฟล์ .txt → ยืนยัน Manual S/N → รอบ 2 อัตโนมัติ → ตรวจซ้ำ Excel ชีทละ MODEL",
        ),
        "🔧 Rework 13 ขั้น": (
            "🔧 Production — Rework 13 ขั้น",
            "Analyze Fail Before Process → Create Rework (36 อาการ) → Reload Data → กดดินสอ Pass ครบทุกแถว",
        ),
        "🛠 Cancel SN": (
            "🛠 Engineer — Cancel SN",
            "Single / Cascade · Already Cancelled → ลอง Process ถัดไปอัตโนมัติ · ส่งออก cancel_result_*.csv",
        ),
        "🔬 Trace Analysis": (
            "🔬 Engineer — Trace Analysis",
            "ค้นหา 180 วัน → กดดินสอ → ตรวจ Serial ใน Popup ตรงเป๊ะ → Update · ส่งออก analysis_result_*.csv",
        ),
    }

    def _build(self) -> None:
        self.grid_columnconfigure(0, weight=5, uniform="auto")
        self.grid_columnconfigure(1, weight=6, uniform="auto")
        self.grid_rowconfigure(1, weight=1)

        # หัวข้อโหมดปัจจุบัน + ป้าย Esc หยุดฉุกเฉิน + สถานะ
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        top.grid_columnconfigure(0, weight=1)

        title_col = ctk.CTkFrame(top, fg_color="transparent")
        title_col.grid(row=0, column=0, sticky="w")
        self.mode_title_lbl = ctk.CTkLabel(
            title_col,
            text=self.MODE_META["🏭 Trace Record"][0],
            font=ctk.CTkFont(size=20, weight="bold"),
        )
        self.mode_title_lbl.pack(anchor="w")
        self.mode_sub_lbl = ctk.CTkLabel(
            title_col,
            text=self.MODE_META["🏭 Trace Record"][1],
            font=ctk.CTkFont(size=12),
            text_color=("#64748b", "#94a3b8"),
        )
        self.mode_sub_lbl.pack(anchor="w", pady=(2, 0))

        right_meta = ctk.CTkFrame(top, fg_color="transparent")
        right_meta.grid(row=0, column=1, sticky="e")

        self.status_lbl = ctk.CTkLabel(
            right_meta,
            text="● พร้อมใช้งาน",
            text_color=("#059669", "#4ade80"),
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.status_lbl.pack(side="left", padx=(0, 10))

        esc_pill = ctk.CTkLabel(
            right_meta,
            text="กด Esc หยุดฉุกเฉินทันที",
            fg_color=("#fee2e2", "#3b1720"),
            text_color=("#dc2626", "#f87171"),
            corner_radius=99,
            padx=12,
            pady=4,
            font=ctk.CTkFont(size=11, weight="bold"),
        )
        esc_pill.pack(side="left")

        # ฝั่งซ้าย: การ์ดฟอร์มของโหมดที่เลือกจาก Sidebar
        self.left_host = ctk.CTkFrame(
            self,
            corner_radius=16,
            fg_color=("#ffffff", "#131e33"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
        )
        self.left_host.grid(row=1, column=0, sticky="nsew", padx=(0, PAD))
        self.left_host.grid_columnconfigure(0, weight=1)
        self.left_host.grid_rowconfigure(0, weight=1)

        self.subtabs: dict[str, ctk.CTkScrollableFrame] = {}
        self._build_trace_record_tab()
        self._build_rework_tab()
        self._build_cancel_tab()
        self._build_analysis_tab()

        # ฝั่งขวา: บันทึกการทำงานร่วม (โทนคอนโซลเข้มคมชัดทั้งโหมดสว่างและมืด)
        right = ctk.CTkFrame(
            self,
            corner_radius=16,
            fg_color=("#ffffff", "#131e33"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
        )
        right.grid(row=1, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        rhead = ctk.CTkFrame(right, fg_color="transparent")
        rhead.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 8))
        ctk.CTkLabel(
            rhead, text="บันทึกการทำงาน Auto SIIX", font=ctk.CTkFont(size=14, weight="bold")
        ).pack(side="left")
        self.progress_lbl = ctk.CTkLabel(
            rhead, text="", text_color=("#0284c7", "#38bdf8"), font=ctk.CTkFont(size=12, weight="bold")
        )
        self.progress_lbl.pack(side="left", padx=10)
        ctk.CTkButton(
            rhead,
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
            right,
            corner_radius=12,
            fg_color="#0c1424",
            text_color="#e2e8f0",
            font=ctk.CTkFont(family="Consolas", size=12),
        )
        self.log_box.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 10))
        self.log_box._textbox.tag_config("ok", foreground="#4ade80")
        self.log_box._textbox.tag_config("bad", foreground="#f87171")
        self.log_box._textbox.tag_config("warn", foreground="#fbbf24")
        self.log_box._textbox.tag_config("head", foreground="#38bdf8")

        self.progress = ctk.CTkProgressBar(right, progress_color="#0284c7", height=8, corner_radius=99)
        self.progress.set(0)
        self.progress.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 14))

        self.select_mode("🏭 Trace Record")

    def select_mode(self, name: str) -> None:
        """สลับไปยัง 1 ใน 4 โหมด Auto SIIX จาก Left Sidebar"""
        if name in self.MODE_META:
            title, sub = self.MODE_META[name]
            self.mode_title_lbl.configure(text=title)
            self.mode_sub_lbl.configure(text=sub)
        self._switch_subtab(name)

    def _switch_subtab(self, name: str) -> None:
        for key, frame in self.subtabs.items():
            if key == name:
                frame.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
            else:
                frame.grid_forget()

    def _action_row(self, parent, start_text: str, start_cmd):
        """สร้างปุ่ม เริ่ม / หยุด / ฉุกเฉิน ชุดมาตรฐาน"""
        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.pack(fill="x", pady=(8, 4))
        btn_start = ctk.CTkButton(
            bar, text=start_text, height=40, fg_color="#2ea043", hover_color="#238636",
            font=ctk.CTkFont(size=14, weight="bold"), command=start_cmd,
        )
        btn_start.pack(fill="x", pady=(0, 6))
        sub = ctk.CTkFrame(bar, fg_color="transparent")
        sub.pack(fill="x")
        sub.grid_columnconfigure(0, weight=1, uniform="s")
        sub.grid_columnconfigure(1, weight=1, uniform="s")
        btn_stop = ctk.CTkButton(
            sub, text="■ หยุด (จบตัวนี้)", height=34, state="disabled",
            fg_color="#9e6a03", hover_color="#7d5302", command=self.stop_graceful,
        )
        btn_stop.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        btn_emg = ctk.CTkButton(
            sub, text="‼ ฉุกเฉิน (Esc)", height=34,
            fg_color="#da3633", hover_color="#b62324", command=self.stop_emergency,
        )
        btn_emg.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        return btn_start, btn_stop, btn_emg

    # ---- แท็บ 1: Production — Trace Record ---------------------------

    def _build_trace_record_tab(self) -> None:
        tab = ctk.CTkScrollableFrame(self.left_host, corner_radius=12)
        self.subtabs["🏭 Trace Record"] = tab

        ctk.CTkLabel(tab, text="1 · เลือก Process ใน Job Configuration (Judge)", font=ctk.CTkFont(weight="bold")).pack(anchor="w", pady=(4, 4))
        prow = ctk.CTkFrame(tab, fg_color="transparent")
        prow.pack(fill="x", pady=(0, 10))
        self.prod_proc_menu = ctk.CTkOptionMenu(
            prow, values=[auto_siix.PROC_FROM_WEB, *auto_siix.DEFAULT_PROCESSES]
        )
        self.prod_proc_menu.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(prow, text="🔄 อ่านจากเว็บ", width=110, command=self._refresh_prod_processes).pack(side="right")

        ctk.CTkLabel(tab, text="2 · สแกน Tracking แล้วเลือกไฟล์ Serial (.txt)", font=ctk.CTkFont(weight="bold")).pack(anchor="w", pady=(4, 4))
        self.track_var = tk.StringVar()
        self.track_entry = ctk.CTkEntry(
            tab, textvariable=self.track_var, placeholder_text="เช่น 2601010001-0001 (สแกนครบจะเด้งให้เลือกไฟล์เอง)",
            font=ctk.CTkFont(family="Consolas", size=14), height=38,
        )
        self.track_entry.pack(fill="x", pady=(0, 4))
        self.track_entry.bind("<Return>", lambda _e: self._add_prod_job())
        self.track_var.trace_add("write", lambda *_: self._on_track_typed())

        self.track_hint = ctk.CTkLabel(tab, text="รอสแกน Tracking… (เลือกทีเดียวได้หลายไฟล์ — 1 ไฟล์ = 1 ชุด)", text_color="#9aa4b2", font=ctk.CTkFont(size=11))
        self.track_hint.pack(anchor="w", pady=(0, 6))

        ctk.CTkButton(
            tab, text="📂 เลือกไฟล์ Serial (.txt) — เลือกได้หลายไฟล์", fg_color="#0e8a6e", hover_color="#0b6f58",
            command=self._add_prod_job,
        ).pack(fill="x", pady=(0, 8))

        # คิวงาน (Treeview)
        qhead = ctk.CTkFrame(tab, fg_color="transparent")
        qhead.pack(fill="x")
        self.queue_lbl = ctk.CTkLabel(qhead, text="คิวงาน: 0 Tracking | 0 serial", font=ctk.CTkFont(weight="bold"))
        self.queue_lbl.pack(side="left")
        ctk.CTkButton(qhead, text="ล้างคิว", width=68, height=26, fg_color="transparent", border_width=1, command=self._clear_prod_jobs).pack(side="right")
        ctk.CTkButton(qhead, text="ลบที่เลือก", width=78, height=26, fg_color="transparent", border_width=1, command=self._del_prod_job).pack(side="right", padx=6)

        tree_frame = ctk.CTkFrame(tab, fg_color="#1a1d24", corner_radius=8)
        tree_frame.pack(fill="x", pady=(6, 8))
        self.prod_tree = ttk.Treeview(
            tree_frame,
            columns=("tracking", "file", "count", "status"),
            show="headings",
            height=6,
        )
        for col, txt, w in (
            ("tracking", "Tracking", 125),
            ("file", "ไฟล์ (1 ไฟล์ = 1 ชุด)", 145),
            ("count", "Serial", 52),
            ("status", "สถานะ", 95),
        ):
            self.prod_tree.heading(col, text=txt)
            self.prod_tree.column(col, width=w, anchor="center" if col in ("count", "status") else "w")
        self.prod_tree.pack(fill="x", expand=True, padx=4, pady=4)

        self.verify_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            tab, text="🔍 รันเสร็จแล้วค้นในเว็บตรวจซ้ำให้เลย (verify_*.xlsx)", variable=self.verify_var
        ).pack(anchor="w", pady=(4, 4))

        self.prod_start_btn, self.prod_stop_btn, _ = self._action_row(tab, "▶ เริ่ม Trace Record", self._start_trace_record)

    def _on_track_typed(self) -> None:
        if self._track_after:
            try:
                self.after_cancel(self._track_after)
            except Exception:
                pass
            self._track_after = None
        val = self.track_var.get().strip()
        if not val:
            self.track_hint.configure(text="รอสแกน Tracking…", text_color="#9aa4b2")
            return
        if auto_siix.RE_TRACKING.match(val):
            self.track_hint.configure(text=f"✓ {val} — กำลังเปิดให้เลือกไฟล์ serial…", text_color="#7ee787")
            self._track_after = self.after(350, self._add_prod_job)
        else:
            self.track_hint.configure(text=f"'{val}' ยังไม่ครบรูปแบบ (ต้องเป็น เช่น 2601010001-0001)", text_color="#e3b341")

    def _add_prod_job(self) -> None:
        if self.running:
            self._log("⚠ กำลังทำงานอยู่ — หยุดก่อนถึงจะเพิ่มงานได้")
            return
        trk = self.track_var.get().strip()
        paths = filedialog.askopenfilenames(
            title=f"เลือกไฟล์ Serial ของ {trk or 'Tracking ในไฟล์'} (Ctrl/Shift เลือกหลายไฟล์ได้)",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not paths:
            return
        added_sets = 0
        for p in sorted(paths, key=lambda x: Path(x).name.lower()):
            try:
                groups = auto_siix.parse_prod_file(p, default_tracking=trk)
            except Exception as exc:
                self._log(f"✗ อ่านไฟล์ {Path(p).name} ไม่ได้: {exc}")
                continue
            for g in groups:
                if not g["tracking"]:
                    self._log(f"✗ ไม่รู้ว่า serial {len(g['serials'])} ตัวใน {Path(p).name} เป็นของ Tracking ไหน — สแกน Tracking ก่อน")
                    continue
                self._job_seq += 1
                jid = f"job{self._job_seq}"
                job = {"id": jid, "tracking": g["tracking"], "file": Path(p).name, "serials": g["serials"]}
                self.prod_jobs.append(job)
                self.prod_tree.insert("", "end", iid=jid, values=(job["tracking"], job["file"], len(job["serials"]), "รอทำ"))
                self._log(f"➕ เพิ่ม {job['tracking']} ({len(job['serials'])} serial) จาก {job['file']}")
                added_sets += 1
        if added_sets:
            self.track_var.set("")
            self.track_hint.configure(text=f"เพิ่มแล้ว {added_sets} ชุด — สแกน Tracking ตัวถัดไปได้เลย", text_color="#7ee787")
        self._update_prod_queue_label()

    def _del_prod_job(self) -> None:
        if self.running:
            return
        sel = set(self.prod_tree.selection())
        for iid in sel:
            self.prod_tree.delete(iid)
        self.prod_jobs = [j for j in self.prod_jobs if j["id"] not in sel]
        self._update_prod_queue_label()

    def _clear_prod_jobs(self) -> None:
        if self.running:
            return
        for iid in self.prod_tree.get_children():
            self.prod_tree.delete(iid)
        self.prod_jobs.clear()
        self._update_prod_queue_label()
        self._log("✖ ล้างคิวงานแล้ว")

    def _update_prod_queue_label(self) -> None:
        total_s = sum(len(j["serials"]) for j in self.prod_jobs)
        trks = len({j["tracking"] for j in self.prod_jobs})
        self.queue_lbl.configure(text=f"คิวงาน: {len(self.prod_jobs)} ชุด | {trks} Tracking | {total_s} serial")

    # ---- การ์ดรายการ Serial ร่วมของ Trace Analysis / Rework -----------

    def _build_shared_ana_card(self, parent, prefix: str):
        ctk.CTkLabel(parent, text="1 · สแกน S/N (18 หลักเก็บเอง) หรือเลือกไฟล์ .txt", font=ctk.CTkFont(weight="bold")).pack(anchor="w", pady=(4, 4))
        scan_var = tk.StringVar()
        entry = ctk.CTkEntry(
            parent, textvariable=scan_var, placeholder_text="ยิงบาร์โค้ด 18 หลักเข้ามาได้เลย ไม่ต้องกด Enter",
            font=ctk.CTkFont(family="Consolas", size=13), height=36,
        )
        entry.pack(fill="x", pady=(0, 4))
        hint = ctk.CTkLabel(parent, text="รายการเซฟอัตโนมัติที่ log/scan_serial.txt", text_color="#9aa4b2", font=ctk.CTkFont(size=11))
        hint.pack(anchor="w", pady=(0, 4))

        def on_enter(_e=None):
            val = scan_var.get().strip()
            scan_var.set("")
            if not val:
                return
            ok, msg = self._ana_add_serial(val)
            hint.configure(text=msg, text_color="#7ee787" if ok else "#e3b341")
            return "break"

        def on_typed(*_):
            if len(scan_var.get().strip()) >= auto_siix.SERIAL_LENGTH:
                on_enter()

        entry.bind("<Return>", on_enter)
        scan_var.trace_add("write", on_typed)

        lbox = tk.Listbox(parent, height=7, selectmode="extended", bg="#14171f", fg="#e6edf3", font=("Consolas", 10), bd=0, highlightthickness=1)
        lbox.pack(fill="x", pady=(0, 6))

        btns = ctk.CTkFrame(parent, fg_color="transparent")
        btns.pack(fill="x", pady=(0, 8))
        ctk.CTkButton(btns, text="📂 เลือกไฟล์", width=95, height=30, fg_color="#0e8a6e", command=self._ana_pick_files).pack(side="left", padx=(0, 4))
        ctk.CTkButton(btns, text="🗑 ลบที่เลือก", width=95, height=30, fg_color="transparent", border_width=1, command=lambda: self._ana_del_selected(lbox)).pack(side="left", padx=(0, 4))
        ctk.CTkButton(btns, text="✖ ล้าง", width=66, height=30, fg_color="transparent", border_width=1, command=self._ana_clear).pack(side="left", padx=(0, 4))
        ctk.CTkButton(btns, text="↩ ครั้งก่อน", width=84, height=30, fg_color="transparent", border_width=1, command=self._ana_load_last).pack(side="left")

        lbl = ctk.CTkLabel(parent, text="ยังไม่มี serial", text_color="#e3b341", font=ctk.CTkFont(size=11))
        lbl.pack(anchor="w", pady=(0, 6))
        setattr(self, f"{prefix}_lbox", lbox)
        setattr(self, f"{prefix}_count_lbl", lbl)

    def _ana_add_serial(self, sn: str) -> tuple[bool, str]:
        if self.running:
            return False, "⚠ กำลังทำงานอยู่ — แก้รายการไม่ได้"
        if auto_siix.RE_TRACKING.match(sn):
            return False, f"{sn} เป็นเลข Tracking ไม่ใช่ serial — ไม่เก็บ"
        if len(sn) != auto_siix.SERIAL_LENGTH:
            return False, f"{sn} มี {len(sn)} หลัก (ต้อง {auto_siix.SERIAL_LENGTH}) — ไม่เก็บ"
        if sn in self.ana_serials:
            return False, f"{sn} มีอยู่แล้ว (ลำดับที่ {self.ana_serials.index(sn) + 1}) — ไม่เก็บซ้ำ"
        self.ana_serials.append(sn)
        self._ana_sync_views()
        return True, f"✓ เก็บ {sn} แล้ว — รวม {len(self.ana_serials)} ตัว"

    def _ana_sync_views(self) -> None:
        for prefix in ("rw", "eng"):
            lbox = getattr(self, f"{prefix}_lbox", None)
            lbl = getattr(self, f"{prefix}_count_lbl", None)
            if lbox is not None:
                lbox.delete(0, "end")
                for i, sn in enumerate(self.ana_serials, start=1):
                    lbox.insert("end", f"{i:>3}.  {sn}")
                lbox.see("end")
            if lbl is not None:
                if self.ana_serials:
                    lbl.configure(
                        text=f"รวม {len(self.ana_serials)} serial | ตัวแรก {self.ana_serials[0]} | ตัวสุดท้าย {self.ana_serials[-1]}",
                        text_color="#7ee787",
                    )
                else:
                    lbl.configure(text="ยังไม่มี serial — สแกนใส่ช่องข้างบน หรือกด เลือกไฟล์", text_color="#e3b341")
        try:
            auto_siix.out_path(self._log_dir(), auto_siix.ANA_SCAN_FILE).write_text(
                "\n".join(self.ana_serials) + ("\n" if self.ana_serials else ""), encoding="utf-8"
            )
        except Exception:
            pass

    def _ana_pick_files(self) -> None:
        if self.running:
            return
        paths = filedialog.askopenfilenames(
            title="เลือกไฟล์ Serial (.txt) — เลือกได้หลายไฟล์",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not paths:
            return
        sns, warns = auto_siix.read_serial_files(sorted(paths, key=lambda x: Path(x).name.lower()))
        for w in warns[:6]:
            self._log(f"  ⚠ {w}")
        added = 0
        for sn in sns:
            if sn not in self.ana_serials:
                self.ana_serials.append(sn)
                added += 1
        self._ana_sync_views()
        self._log(f"📁 เพิ่มจากไฟล์ {added} ตัว (รวม {len(self.ana_serials)} ตัว)")

    def _ana_del_selected(self, lbox: tk.Listbox) -> None:
        if self.running:
            return
        sel = set(lbox.curselection())
        if not sel:
            return
        self.ana_serials = [sn for i, sn in enumerate(self.ana_serials) if i not in sel]
        self._ana_sync_views()
        self._log(f"🗑 ลบออก {len(sel)} ตัว")

    def _ana_clear(self) -> None:
        if self.running:
            return
        n = len(self.ana_serials)
        self.ana_serials.clear()
        self._ana_sync_views()
        self._log(f"✖ ล้างรายการ serial ทั้งหมด {n} ตัว")

    def _ana_load_last(self) -> None:
        if self.running:
            return
        p = auto_siix.out_path(self._log_dir(), auto_siix.ANA_SCAN_FILE)
        if not p.exists():
            self._log("⚠ ยังไม่มีรายการครั้งก่อนเก็บไว้")
            return
        sns, _ = auto_siix.read_serial_files([p])
        added = 0
        for sn in sns:
            if sn not in self.ana_serials:
                self.ana_serials.append(sn)
                added += 1
        self._ana_sync_views()
        self._log(f"↩ เอารายการครั้งก่อนกลับมา {added} ตัว")

    # ---- แท็บ 2: Production — Rework 13 ขั้น -------------------------

    def _build_rework_tab(self) -> None:
        tab = ctk.CTkScrollableFrame(self.left_host, corner_radius=12)
        self.subtabs["🔧 Rework 13 ขั้น"] = tab
        self._build_shared_ana_card(tab, "rw")

        ctk.CTkLabel(tab, text="2 · ค่าที่จะกรอกให้ทุก serial (13 ขั้น)", font=ctk.CTkFont(weight="bold")).pack(anchor="w", pady=(6, 4))

        def row_entry(label: str, default: str):
            r = ctk.CTkFrame(tab, fg_color="transparent")
            r.pack(fill="x", pady=3)
            ctk.CTkLabel(r, text=label, width=115, anchor="w").pack(side="left")
            e = ctk.CTkEntry(r)
            e.insert(0, default)
            e.pack(side="left", fill="x", expand=True)
            return e

        self.rw_msg_entry = row_entry("Error Message", auto_siix.RW_ERROR_MSG)
        self.rw_pos_entry = row_entry("Position", auto_siix.RW_POSITION)

        r_def = ctk.CTkFrame(tab, fg_color="transparent")
        r_def.pack(fill="x", pady=3)
        ctk.CTkLabel(r_def, text="Defect Symptom", width=115, anchor="w").pack(side="left")
        self.rw_def_menu = ctk.CTkOptionMenu(r_def, values=list(auto_siix.RW_DEFECT_OPTIONS))
        self.rw_def_menu.set(auto_siix.RW_DEFECT)
        self.rw_def_menu.pack(side="left", fill="x", expand=True)

        r_act = ctk.CTkFrame(tab, fg_color="transparent")
        r_act.pack(fill="x", pady=3)
        ctk.CTkLabel(r_act, text="Rework Action", width=115, anchor="w").pack(side="left")
        self.rw_act_menu = ctk.CTkOptionMenu(r_act, values=list(auto_siix.RW_ACTION_OPTIONS))
        self.rw_act_menu.set(auto_siix.RW_ACTION)
        self.rw_act_menu.pack(side="left", fill="x", expand=True)

        self.rw_start_btn, self.rw_stop_btn, _ = self._action_row(tab, "🔧 เริ่ม Rework 13 ขั้น", self._start_rework)

    # ---- แท็บ 3: Engineer — Cancel SN --------------------------------

    def _build_cancel_tab(self) -> None:
        tab = ctk.CTkScrollableFrame(self.left_host, corner_radius=12)
        self.subtabs["🛠 Cancel SN"] = tab

        ctk.CTkLabel(tab, text="1 · โหลดไฟล์ Serial (.txt) หรือพิมพ์/สแกน", font=ctk.CTkFont(weight="bold")).pack(anchor="w", pady=(4, 4))
        frow = ctk.CTkFrame(tab, fg_color="transparent")
        frow.pack(fill="x", pady=(0, 6))
        ctk.CTkButton(frow, text="📂 โหลดไฟล์ .txt", fg_color="#0e8a6e", command=self._load_cancel_file).pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(frow, text="✖ ล้างไฟล์", width=90, fg_color="transparent", border_width=1, command=self._clear_cancel_file).pack(side="right")

        self.cancel_file_lbl = ctk.CTkLabel(tab, text="ยังไม่โหลดไฟล์ (หรือพิมพ์/สแกนทีละตัวด้านล่าง)", text_color="#e3b341", font=ctk.CTkFont(size=11))
        self.cancel_file_lbl.pack(anchor="w", pady=(0, 6))

        srow = ctk.CTkFrame(tab, fg_color="transparent")
        srow.pack(fill="x", pady=(0, 10))
        self.cancel_scan_entry = ctk.CTkEntry(srow, placeholder_text="เพิ่ม serial ด้วยมือ / ยิงบาร์โค้ดแล้ว Enter")
        self.cancel_scan_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.cancel_scan_entry.bind("<Return>", lambda _e: self._add_cancel_single())
        ctk.CTkButton(srow, text="เพิ่ม", width=70, command=self._add_cancel_single).pack(side="right")

        ctk.CTkLabel(tab, text="2 · ตั้งค่า Cancel SN", font=ctk.CTkFont(weight="bold")).pack(anchor="w", pady=(4, 4))
        prow = ctk.CTkFrame(tab, fg_color="transparent")
        prow.pack(fill="x", pady=(0, 6))
        self.cancel_proc_menu = ctk.CTkOptionMenu(
            prow, values=[auto_siix.PROC_FROM_WEB, *auto_siix.DEFAULT_PROCESSES]
        )
        self.cancel_proc_menu.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(prow, text="🔄 อ่านจากเว็บ", width=110, command=self._refresh_cancel_processes).pack(side="right")

        self.cancel_mode_seg = ctk.CTkSegmentedButton(tab, values=["ตามเว็บ", "Only this", "Cascade"])
        self.cancel_mode_seg.set("ตามเว็บ")
        self.cancel_mode_seg.pack(fill="x", pady=(2, 8))

        self.try_next_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(tab, text="Already Cancelled → ลอง process ถัดไป", variable=self.try_next_var).pack(anchor="w", pady=2)
        self.stop_one_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(tab, text="หยุดหลังทำ 1 serial (ไว้ทดสอบ)", variable=self.stop_one_var).pack(anchor="w", pady=2)

        self.cancel_start_btn, self.cancel_stop_btn, _ = self._action_row(tab, "🛠 เริ่ม Cancel SN", self._start_cancel_sn)

    def _load_cancel_file(self) -> None:
        path = filedialog.askopenfilename(title="เลือกไฟล์ Serial (.txt)", filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if not path:
            return
        lines = [ln.strip() for ln in Path(path).read_text(encoding="utf-8-sig", errors="replace").splitlines() if ln.strip()]
        self.cancel_serials = list(dict.fromkeys(lines))
        self.cancel_file_lbl.configure(text=f"โหลดแล้ว {len(self.cancel_serials)} serial จาก {Path(path).name}", text_color="#7ee787")
        self._log(f"📁 โหลดไฟล์ Cancel SN สำเร็จ: {len(self.cancel_serials)} serial")

    def _clear_cancel_file(self) -> None:
        self.cancel_serials.clear()
        self.cancel_file_lbl.configure(text="ล้างรายการแล้ว", text_color="#e3b341")

    def _add_cancel_single(self) -> None:
        val = self.cancel_scan_entry.get().strip()
        self.cancel_scan_entry.delete(0, "end")
        if val and val not in self.cancel_serials:
            self.cancel_serials.append(val)
            self.cancel_file_lbl.configure(text=f"รายการ Cancel SN: {len(self.cancel_serials)} serial", text_color="#7ee787")
            self._log(f"➕ เพิ่ม Cancel SN: {val}")

    # ---- แท็บ 4: Engineer — Trace Analysis (ดินสอ -> Update) ---------

    def _build_analysis_tab(self) -> None:
        tab = ctk.CTkScrollableFrame(self.left_host, corner_radius=12)
        self.subtabs["🔬 Trace Analysis"] = tab
        self._build_shared_ana_card(tab, "eng")
        ctk.CTkLabel(
            tab,
            text="ทีละ serial: ใส่ในช่อง Serial → SEARCH → กดดินสอ → กด Update\n"
                 "ตัวที่ไม่มีดินสอหรือค้นไม่เจอจะข้ามแล้วสรุปลง analysis_result_*.csv",
            text_color="#9aa4b2", justify="left", font=ctk.CTkFont(size=11),
        ).pack(anchor="w", pady=(4, 6))
        self.eng_start_btn, self.eng_stop_btn, _ = self._action_row(tab, "🔬 เริ่ม Trace Analysis", self._start_analysis)

    # ---- รันงานใน Background Thread ----------------------------------

    def _set_busy(self, busy: bool) -> None:
        self.running = busy
        state_start = "disabled" if busy else "normal"
        state_stop = "normal" if busy else "disabled"
        for btn in (self.prod_start_btn, self.rw_start_btn, self.cancel_start_btn, self.eng_start_btn):
            btn.configure(state=state_start)
        for btn in (self.prod_stop_btn, self.rw_stop_btn, self.cancel_stop_btn, self.eng_stop_btn):
            btn.configure(state=state_stop)
        self.status_lbl.configure(
            text="● กำลังทำงาน…" if busy else "● พร้อมใช้งาน",
            text_color="#79c0ff" if busy else "#4ade80",
        )

    def _launch_worker(self, target_fn) -> None:
        if self.running:
            self._log("⚠ มีงานกำลังทำอยู่ — รอให้จบก่อน")
            return
        self.flags.reset()
        self.progress.set(0)
        self.progress_lbl.configure(text="")
        self._set_busy(True)

        def run():
            log_fn = lambda m: self.events.put(("log", m))
            prog_fn = lambda d, t, txt: self.events.put(("prog", (d, t, txt)))
            try:
                with self._make_web(log_fn) as web:
                    target_fn(web, log_fn, prog_fn)
            except Exception as exc:
                log_fn(f"✗ ผิดพลาด: {exc}")
            finally:
                self.events.put(("done", None))

        self.worker = threading.Thread(target=run, daemon=True)
        self.worker.start()

    def _refresh_prod_processes(self) -> None:
        def work(web, log_fn, _prog):
            web.open_trace_record()
            opts = web.read_trace_processes()
            log_fn(f"  Process (Trace Record): {' → '.join(opts)}")
            self.events.put(("prod_opts", opts))
        self._launch_worker(work)

    def _refresh_cancel_processes(self) -> None:
        def work(web, log_fn, _prog):
            web.open_sn_cancel()
            opts = web.read_process_options()
            log_fn(f"  Process (Cancel SN): {' → '.join(opts)}")
            self.events.put(("cancel_opts", opts))
        self._launch_worker(work)

    def _start_trace_record(self) -> None:
        if not self.prod_jobs:
            messagebox.showwarning("คิวว่าง", "กรุณาสแกน Tracking แล้วเลือกไฟล์ Serial (.txt) ก่อน")
            return
        jobs = [dict(j, serials=list(j["serials"])) for j in self.prod_jobs]
        cfg = {"judge": self.prod_proc_menu.get(), "verify": bool(self.verify_var.get())}

        def work(web, log_fn, prog_fn):
            auto_siix.run_trace_record_job(
                web, jobs, cfg, self._log_dir(),
                log=log_fn, progress_cb=prog_fn,
                job_status_cb=lambda jid, st: self.events.put(("job_st", (jid, st))),
                flags=self.flags,
            )
        self._launch_worker(work)

    def _start_rework(self) -> None:
        if not self.ana_serials:
            messagebox.showwarning("ยังไม่มี Serial", "สแกนหรือเลือกไฟล์ Serial ก่อน")
            return
        sns = list(self.ana_serials)
        cfg = {
            "error_msg": self.rw_msg_entry.get().strip(),
            "position": self.rw_pos_entry.get().strip(),
            "defect": self.rw_def_menu.get(),
            "action": self.rw_act_menu.get(),
        }
        self._launch_worker(
            lambda web, log_fn, prog_fn: auto_siix.run_production_rework_job(
                web, sns, cfg, self._log_dir(), log=log_fn, progress_cb=prog_fn, flags=self.flags
            )
        )

    def _start_cancel_sn(self) -> None:
        if not self.cancel_serials:
            messagebox.showwarning("ยังไม่มี Serial", "โหลดไฟล์ .txt หรือเพิ่ม serial ก่อน")
            return
        sns = list(self.cancel_serials)
        mode_map = {"ตามเว็บ": "web", "Only this": "single", "Cascade": "cascade"}
        cfg = {
            "start_process": self.cancel_proc_menu.get(),
            "cancel_mode": mode_map.get(self.cancel_mode_seg.get(), "web"),
            "try_next": bool(self.try_next_var.get()),
            "stop_after_one": bool(self.stop_one_var.get()),
        }
        self._launch_worker(
            lambda web, log_fn, prog_fn: auto_siix.run_cancel_sn_job(
                web, sns, cfg, self._log_dir(), log=log_fn, progress_cb=prog_fn, flags=self.flags
            )
        )

    def _start_analysis(self) -> None:
        if not self.ana_serials:
            messagebox.showwarning("ยังไม่มี Serial", "สแกนหรือเลือกไฟล์ Serial ก่อน")
            return
        sns = list(self.ana_serials)
        self._launch_worker(
            lambda web, log_fn, prog_fn: auto_siix.run_engineer_analysis_job(
                web, sns, self._log_dir(), log=log_fn, progress_cb=prog_fn, flags=self.flags
            )
        )

    def stop_graceful(self) -> None:
        if self.running:
            self.flags.request_stop()
            self._log("⏸ สั่งหยุด (จะหยุดหลังทำตัวปัจจุบันเสร็จ)")

    def stop_emergency(self) -> None:
        if self.running:
            self.flags.request_emergency()
            self._log("‼ หยุดฉุกเฉินทันที!")

    # ---- Queue Drain + Color Log ------------------------------------

    def _log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}\n"
        tag = None
        if any(k in msg for k in ("━", "═", "=====", "↻", "──")):
            tag = "head"
        elif any(k in msg for k in ("✗", "✘", "‼")):
            tag = "bad"
        elif any(k in msg for k in ("⏱", "⚠")):
            tag = "warn"
        elif "✓" in msg or "💾" in msg:
            tag = "ok"
        if tag:
            self.log_box._textbox.insert("end", line, tag)
        else:
            self.log_box.insert("end", line)
        self.log_box.see("end")

    def _drain(self) -> None:
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self._log(payload)
            elif kind == "prog":
                done, total, txt = payload
                self.progress.set(done / total if total else 0)
                self.progress_lbl.configure(text=f"{done}/{total} · {txt}")
            elif kind == "job_st":
                jid, st = payload
                try:
                    self.prod_tree.set(jid, "status", st)
                except Exception:
                    pass
            elif kind == "prod_opts":
                vals = [auto_siix.PROC_FROM_WEB, *payload]
                self.prod_proc_menu.configure(values=vals)
            elif kind == "cancel_opts":
                vals = [auto_siix.PROC_FROM_WEB, *payload]
                self.cancel_proc_menu.configure(values=vals)
            elif kind == "done":
                self._set_busy(False)
                # เซฟ run_log_*.txt ลงโฟลเดอร์ log อัตโนมัติเหมือน AutoSIIXTool v40
                try:
                    content = self.log_box.get("1.0", "end").strip()
                    if content:
                        p = auto_siix.out_path(self._log_dir(), f"run_log_{datetime.now():%Y%m%d_%H%M%S}.txt")
                        p.write_text(content + "\n", encoding="utf-8")
                except Exception:
                    pass
        self.after(100, self._drain)
