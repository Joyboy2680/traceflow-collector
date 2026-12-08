"""หน้าจอควบคุม Mobile Server ในตัว (เชื่อมมือถือทันทีเมื่อเปิดโปรแกรม)"""

from __future__ import annotations

import webbrowser
from tkinter import messagebox
from typing import Any

import customtkinter as ctk

from core import config


class MobileServerPanel(ctk.CTkFrame):
    """แผงควบคุมและแสดงสถานะ Mobile Server ภายในโปรแกรม Desktop"""

    def __init__(self, master, app):
        super().__init__(master, fg_color="transparent")
        self.app = app
        self._last_log_sig: tuple[int, str] = (-1, "")
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)
        self._build()

    def _build(self) -> None:
        # 1) หัวข้อหน้า + ป้ายสถานะสด
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        head.grid_columnconfigure(0, weight=1)

        title_col = ctk.CTkFrame(head, fg_color="transparent")
        title_col.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            title_col,
            text="📱 Mobile Server (ระบบหลังบ้านเชื่อมมือถือในตัว)",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).pack(anchor="w")
        ctk.CTkLabel(
            title_col,
            text="เปิดโปรแกรมนี้ปุ๊บ มือถือ Android / เบราว์เซอร์ในวง LAN เชื่อมต่อและสั่งงานได้ทันทีโดยไม่ต้องเปิดหน้าต่างคำสั่งแยก",
            font=ctk.CTkFont(size=12),
            text_color=("#64748b", "#94a3b8"),
        ).pack(anchor="w", pady=(2, 0))

        self.status_badge = ctk.CTkLabel(
            head,
            text="🟡 กำลังเริ่มต้น...",
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=("#fef3c7", "#3a2e12"),
            text_color=("#b45309", "#fbbf24"),
            corner_radius=99,
            padx=14,
            pady=6,
        )
        self.status_badge.grid(row=0, column=1, sticky="e")

        # 2) การ์ดลิงก์เชื่อมต่อมือถือ (Highlight)
        conn = ctk.CTkFrame(
            self,
            corner_radius=16,
            fg_color=("#ffffff", "#131e33"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
        )
        conn.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        conn.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            conn,
            text="ลิงก์สำหรับเชื่อมแอปมือถือ TraceFlow Mobile หรือเปิดผ่าน Chrome / Safari บนมือถือ",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("#64748b", "#94a3b8"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=16, pady=(14, 4))

        self.url_label = ctk.CTkLabel(
            conn,
            text="https://127.0.0.1:8000",
            font=ctk.CTkFont(family="Consolas", size=22, weight="bold"),
            text_color=("#0284c7", "#38bdf8"),
        )
        self.url_label.grid(row=1, column=0, sticky="w", padx=16, pady=(0, 6))

        url_btns = ctk.CTkFrame(conn, fg_color="transparent")
        url_btns.grid(row=1, column=1, sticky="e", padx=16, pady=(0, 6))
        self.copy_btn = ctk.CTkButton(
            url_btns,
            text="📋 คัดลอก URL",
            width=120,
            height=36,
            corner_radius=10,
            fg_color="#0284c7",
            hover_color="#0369a1",
            font=ctk.CTkFont(weight="bold"),
            command=self._copy_url,
        )
        self.copy_btn.pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            url_btns,
            text="🌐 เปิดในเบราว์เซอร์",
            width=142,
            height=36,
            corner_radius=10,
            fg_color=("#f1f6fb", "#19263d"),
            hover_color=("#e0f2fe", "#223452"),
            text_color=("#0f172a", "#f1f5f9"),
            command=self._open_browser,
        ).pack(side="left")

        self.meta_label = ctk.CTkLabel(
            conn,
            text="กำลังตรวจหา IP ในวง LAN...",
            font=ctk.CTkFont(size=12),
            text_color=("#475569", "#94a3b8"),
            anchor="w",
        )
        self.meta_label.grid(row=2, column=0, columnspan=2, sticky="ew", padx=16, pady=(0, 14))

        # 3) การ์ดควบคุมและตั้งค่าเซิร์ฟเวอร์
        ctrl = ctk.CTkFrame(
            self,
            corner_radius=16,
            fg_color=("#ffffff", "#131e33"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
        )
        ctrl.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        ctrl.grid_columnconfigure(0, weight=1)

        row_top = ctk.CTkFrame(ctrl, fg_color="transparent")
        row_top.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 10))

        self.btn_start = ctk.CTkButton(
            row_top,
            text="▶ เริ่มเซิร์ฟเวอร์",
            width=136,
            height=38,
            corner_radius=10,
            fg_color="#10b981",
            hover_color="#059669",
            font=ctk.CTkFont(weight="bold"),
            command=self._start_server,
        )
        self.btn_start.pack(side="left", padx=(0, 8))

        self.btn_stop = ctk.CTkButton(
            row_top,
            text="⏹ หยุดเซิร์ฟเวอร์",
            width=130,
            height=38,
            corner_radius=10,
            fg_color="#ef4444",
            hover_color="#dc2626",
            font=ctk.CTkFont(weight="bold"),
            command=self._stop_server,
        )
        self.btn_stop.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            row_top,
            text="↻ รีสตาร์ท",
            width=96,
            height=38,
            corner_radius=10,
            fg_color=("#f1f6fb", "#19263d"),
            hover_color=("#e0f2fe", "#223452"),
            text_color=("#0f172a", "#f1f5f9"),
            command=self._restart_server,
        ).pack(side="left", padx=(0, 16))

        ctk.CTkLabel(row_top, text="พอร์ต:", font=ctk.CTkFont(weight="bold")).pack(side="left", padx=(0, 6))
        self.port_entry = ctk.CTkEntry(row_top, width=82, height=36, corner_radius=10)
        self.port_entry.insert(0, str(self.app.cfg.get("mobile_server_port", 8000)))
        self.port_entry.pack(side="left", padx=(0, 14))

        self.https_var = ctk.BooleanVar(value=bool(self.app.cfg.get("mobile_server_https", True)))
        ctk.CTkCheckBox(
            row_top,
            text="🔒 เปิด HTTPS (แนะนำสำหรับแอป Android & กล้อง)",
            variable=self.https_var,
            command=self._save_server_prefs,
        ).pack(side="left")

        row_bot = ctk.CTkFrame(ctrl, fg_color="transparent")
        row_bot.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 14))
        self.autostart_var = ctk.BooleanVar(value=bool(self.app.cfg.get("mobile_server_autostart", True)))
        ctk.CTkCheckBox(
            row_bot,
            text="🚀 เปิด Mobile Server อัตโนมัติทันทีทุกครั้งที่เปิดโปรแกรมนี้",
            variable=self.autostart_var,
            command=self._save_server_prefs,
        ).pack(side="left")

        ctk.CTkLabel(
            row_bot,
            text="💡 ครั้งแรกบน Windows หาก Firewall ถาม ให้กด Allow access เพื่ออนุญาตให้มือถือเชื่อมต่อ",
            font=ctk.CTkFont(size=11.5),
            text_color=("#64748b", "#94a3b8"),
        ).pack(side="right")

        # 4) บันทึกกิจกรรมจากมือถือแบบเรียลไทม์
        log_card = ctk.CTkFrame(
            self,
            corner_radius=16,
            fg_color=("#ffffff", "#131e33"),
            border_width=1,
            border_color=("#dce7f3", "#22324d"),
        )
        log_card.grid(row=3, column=0, sticky="nsew")
        log_card.grid_columnconfigure(0, weight=1)
        log_card.grid_rowconfigure(1, weight=1)

        log_head = ctk.CTkFrame(log_card, fg_color="transparent")
        log_head.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 8))
        ctk.CTkLabel(
            log_head,
            text="บันทึกการทำงานฝั่ง Mobile Server (เรียลไทม์)",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).pack(side="left")
        self.err_label = ctk.CTkLabel(
            log_head,
            text="",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("#dc2626", "#f87171"),
        )
        self.err_label.pack(side="right")

        self.log_box = ctk.CTkTextbox(
            log_card,
            corner_radius=12,
            fg_color="#0c1424",
            text_color="#e2e8f0",
            font=ctk.CTkFont(family="Consolas", size=12.5),
        )
        self.log_box.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 14))
        self.log_box._textbox.tag_config("ok", foreground="#4ade80")
        self.log_box._textbox.tag_config("warn", foreground="#fbbf24")
        self.log_box._textbox.tag_config("err", foreground="#f87171")

    def _read_port(self) -> int | None:
        raw = self.port_entry.get().strip()
        try:
            port = int(raw)
            if 1 <= port <= 65535:
                return port
        except ValueError:
            pass
        messagebox.showwarning("พอร์ตไม่ถูกต้อง", "กรุณาระบุหมายเลขพอร์ตระหว่าง 1 ถึง 65535 (แนะนำ 8000)")
        return None

    def _save_server_prefs(self) -> None:
        port = self._read_port()
        if port is not None:
            self.app.cfg["mobile_server_port"] = port
        self.app.cfg["mobile_server_https"] = bool(self.https_var.get())
        self.app.cfg["mobile_server_autostart"] = bool(self.autostart_var.get())
        config.save(self.app.cfg)

    def _start_server(self) -> None:
        port = self._read_port()
        if port is None:
            return
        self._save_server_prefs()
        self.app.start_mobile_server(port=port, use_https=bool(self.https_var.get()))
        self.refresh_status(self.app.mobile_server.status())

    def _stop_server(self) -> None:
        self.app.mobile_server.stop()
        self.refresh_status(self.app.mobile_server.status())

    def _restart_server(self) -> None:
        self._start_server()

    def _copy_url(self) -> None:
        url = self.url_label.cget("text")
        try:
            self.clipboard_clear()
            self.clipboard_append(url)
            self.copy_btn.configure(text="✓ คัดลอกแล้ว")
            self.after(1600, lambda: self.copy_btn.configure(text="📋 คัดลอก URL"))
        except Exception:
            pass

    def _open_browser(self) -> None:
        st = self.app.mobile_server.status()
        target = st["local_url"] if st["running"] else st["url"]
        webbrowser.open(target)

    def refresh_status(self, st: dict[str, Any]) -> None:
        """อัปเดตสถานะและบันทึกจาก Mobile Server"""
        if st["running"]:
            self.status_badge.configure(
                text=f"🟢 กำลังทำงาน ({st['scheme'].upper()} :{st['port']})",
                fg_color=("#dcfce7", "#143528"),
                text_color=("#15803d", "#4ade80"),
            )
            self.btn_start.configure(state="disabled")
            self.btn_stop.configure(state="normal")
        elif st["starting"]:
            self.status_badge.configure(
                text="🟡 กำลังเปิดเซิร์ฟเวอร์...",
                fg_color=("#fef3c7", "#3a2e12"),
                text_color=("#b45309", "#fbbf24"),
            )
            self.btn_start.configure(state="disabled")
            self.btn_stop.configure(state="normal")
        else:
            self.status_badge.configure(
                text="🔴 หยุดทำงาน",
                fg_color=("#fee2e2", "#3b171b"),
                text_color=("#b91c1c", "#f87171"),
            )
            self.btn_start.configure(state="normal")
            self.btn_stop.configure(state="disabled")

        self.url_label.configure(text=st["url"])
        user_txt = f"ซิงก์บัญชี: {st['logged_in_user']}" if st["logged_in_user"] else "ยังไม่ได้ล็อกอิน (ใช้โหมด Mock หรือล็อกอินจากมือถือ)"
        self.meta_label.configure(
            text=f"เครื่องนี้: {st['local_url']}  ·  {user_txt}  ·  สแกนบนมือถือ: {st['batch_count']} ตัว  ·  โฟลเดอร์: {st['data_dir']}"
        )
        self.err_label.configure(text=f"⚠ {st['error']}" if st["error"] else "")

        logs = st.get("logs") or []
        sig = (len(logs), logs[-1]["time"] + logs[-1]["message"] if logs else "")
        if sig != self._last_log_sig:
            self._last_log_sig = sig
            self.log_box.delete("1.0", "end")
            if not logs:
                self.log_box.insert("end", "ยังไม่มีกิจกรรมจากฝั่งมือถือ — เปิดแอป TraceFlow Mobile แล้วเชื่อมต่อได้เลย\n")
            else:
                for item in logs:
                    line = f"[{item.get('time', '--:--:--')}] {item.get('message', '')}\n"
                    lvl = item.get("level", "info")
                    tag = lvl if lvl in ("ok", "warn", "err") else None
                    self.log_box.insert("end", line, tag)
                self.log_box.see("end")
