"""หน้า Work Order (#2) สำหรับแอป Desktop (CustomTkinter)

รองรับ:
- เลือก WBS Element (IEE) และ Process แล้วดึงข้อมูล & Export จาก /traceability/trace#2
- นำเข้าไฟล์ CSV / Excel ที่ Export เองจากหน้าเว็บ
- ค้นหาข้อมูล + ดูสรุป KPI + ส่งออก Excel (.xlsx)
- เปิดหน้า Web Dashboard เต็มจอ (/work-order) บนเบราว์เซอร์
"""

from __future__ import annotations

import threading
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from core import work_order


class WorkOrderPanel(ctk.CTkFrame):
    def __init__(self, master, app):
        super().__init__(master, fg_color="transparent")
        self.app = app
        self._busy = False
        self._stop_event = threading.Event()
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)
        self._build_ui()

    def _store(self) -> work_order.WorkOrderStore:
        out_dir = Path(self.app.cfg.get("out_folder") or Path.cwd())
        return work_order.WorkOrderStore(out_dir)

    def _build_ui(self) -> None:
        # 1) Header
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        head.grid_columnconfigure(0, weight=1)

        title_col = ctk.CTkFrame(head, fg_color="transparent")
        title_col.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            title_col,
            text="Work Order Control (#2)",
            font=ctk.CTkFont(size=22, weight="bold"),
        ).pack(anchor="w")
        ctk.CTkLabel(
            title_col,
            text="เลือก WBS (IEE) · เลือก Process · Export & สรุป/ค้นหาข้อมูล",
            font=ctk.CTkFont(size=12),
            text_color=("#64748b", "#94a3b8"),
        ).pack(anchor="w")

        ctk.CTkButton(
            head,
            text="🌐 เปิด Dashboard เต็มจอ",
            height=34,
            corner_radius=10,
            fg_color=("#0284c7", "#0369a1"),
            command=self._open_dashboard,
        ).grid(row=0, column=1, sticky="e")

        # 2) Filter & Actions Card
        ctrl = ctk.CTkFrame(self, corner_radius=14)
        ctrl.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        ctrl.grid_columnconfigure((0, 1, 2, 3), weight=1)

        ctk.CTkLabel(ctrl, text="WBS Element", font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=0, column=0, sticky="w", padx=12, pady=(10, 2)
        )
        self.wbs_var = ctk.StringVar(value="IEE")
        ctk.CTkComboBox(
            ctrl,
            variable=self.wbs_var,
            values=["IEE", "19005419", ""],
        ).grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 10))

        ctk.CTkLabel(ctrl, text="Process", font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=0, column=1, sticky="w", padx=12, pady=(10, 2)
        )
        self.proc_var = ctk.StringVar(value="ทุก Process")
        ctk.CTkComboBox(
            ctrl,
            variable=self.proc_var,
            values=["ทุก Process", *work_order.DEFAULT_PROCESS_OPTIONS],
        ).grid(row=1, column=1, sticky="ew", padx=12, pady=(0, 10))

        ctk.CTkLabel(ctrl, text="Tracking No (ไม่บังคับ)", font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=0, column=2, sticky="w", padx=12, pady=(10, 2)
        )
        self.trk_var = ctk.StringVar()
        ctk.CTkEntry(ctrl, textvariable=self.trk_var, placeholder_text="เช่น 2701040002").grid(
            row=1, column=2, sticky="ew", padx=12, pady=(0, 10)
        )

        ctk.CTkLabel(ctrl, text="ค้นหาด่วน (Search)", font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=0, column=3, sticky="w", padx=12, pady=(10, 2)
        )
        self.query_var = ctk.StringVar()
        q_entry = ctk.CTkEntry(ctrl, textvariable=self.query_var, placeholder_text="Tracking / Material / Lot")
        q_entry.grid(row=1, column=3, sticky="ew", padx=12, pady=(0, 10))
        q_entry.bind("<Return>", lambda _e: self.refresh_view())

        btn_row = ctk.CTkFrame(ctrl, fg_color="transparent")
        btn_row.grid(row=2, column=0, columnspan=4, sticky="ew", padx=12, pady=(0, 12))
        self.fetch_btn = ctk.CTkButton(
            btn_row,
            text="⚡ ดึงข้อมูล & Export (10.0.210.9)",
            fg_color=("#0284c7", "#0369a1"),
            command=self._start_fetch,
        )
        self.fetch_btn.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btn_row,
            text="🔍 ค้นหา / รีเฟรช",
            fg_color=("#334155", "#475569"),
            command=self.refresh_view,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btn_row,
            text="📂 นำเข้า CSV / Excel",
            fg_color="transparent",
            border_width=1,
            text_color=("#0f172a", "#f1f5f9"),
            command=self._import_file,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btn_row,
            text="📊 Export Excel (.xlsx)",
            fg_color=("#16a34a", "#15803d"),
            command=self._export_excel,
        ).pack(side="left")

        self.status_lbl = ctk.CTkLabel(
            btn_row,
            text="พร้อมใช้งาน",
            font=ctk.CTkFont(size=12),
            text_color=("#64748b", "#94a3b8"),
        )
        self.status_lbl.pack(side="right")

        # 3) KPI Strip
        kpi_frame = ctk.CTkFrame(self, fg_color="transparent")
        kpi_frame.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        kpi_frame.grid_columnconfigure((0, 1, 2, 3), weight=1)

        self.kpi_trk = self._make_kpi(kpi_frame, 0, "Tracking No", "0")
        self.kpi_qty = self._make_kpi(kpi_frame, 1, "Quantity รวม", "0")
        self.kpi_ok = self._make_kpi(kpi_frame, 2, "Balance OK", "0", "#16a34a")
        self.kpi_ng = self._make_kpi(kpi_frame, 3, "Balance NG", "0", "#dc2626")

        # 4) Summary & Search Results Box
        self.output_box = ctk.CTkTextbox(self, font=ctk.CTkFont(family="Consolas", size=12))
        self.output_box.grid(row=3, column=0, sticky="nsew")

    def _make_kpi(self, parent, col: int, label: str, val: str, color: str | None = None):
        card = ctk.CTkFrame(parent, corner_radius=12)
        card.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 6, 0))
        ctk.CTkLabel(card, text=label, font=ctk.CTkFont(size=11), text_color=("#64748b", "#94a3b8")).pack(
            anchor="w", padx=12, pady=(8, 0)
        )
        lbl = ctk.CTkLabel(
            card,
            text=val,
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=color if color else ("#0f172a", "#f1f5f9"),
        )
        lbl.pack(anchor="w", padx=12, pady=(0, 8))
        return lbl

    def _open_dashboard(self) -> None:
        st = self.app.mobile_server.status()
        if not st.get("running"):
            self.app.start_mobile_server()
            self.after(1200, self._open_dashboard_url)
            return
        self._open_dashboard_url()

    def _open_dashboard_url(self) -> None:
        st = self.app.mobile_server.status()
        port = st.get("port") or 8000
        scheme = "https" if st.get("https") else "http"
        webbrowser.open(f"{scheme}://127.0.0.1:{port}/work-order")

    def _selected_process(self) -> str:
        val = (self.proc_var.get() or "").strip()
        return "" if val in ("", "ทุก Process") else val

    def _start_fetch(self) -> None:
        if self._busy:
            return
        self._busy = True
        self.fetch_btn.configure(state="disabled")
        self.status_lbl.configure(text="กำลังดึงข้อมูล...")
        wbs = (self.wbs_var.get() or "IEE").strip() or "IEE"
        proc = self._selected_process()
        trk = (self.trk_var.get() or "").strip()

        def worker():
            store = self._store()
            try:
                if self.app.site_cfg.get("mode") == "mock":
                    s_rows, d_rows = work_order.generate_mock_work_orders(wbs=wbs, process=proc, tracking_no=trk)
                    s_cnt = store.upsert_summary(s_rows)
                    d_cnt = store.upsert_details(d_rows)
                    msg = f"✓ [MOCK] นำเข้าสำเร็จ (Summary {s_cnt} · Details {d_cnt} แถว)"
                else:
                    out_dir = Path(self.app.cfg.get("out_folder") or Path.cwd()) / "WorkOrderExport"
                    res = work_order.fetch_and_export_work_order(
                        cfg=self.app.site_cfg,
                        store=store,
                        export_dir=out_dir,
                        wbs=wbs,
                        process=proc,
                        tracking_no=trk,
                        creds=self.app.creds,
                        stop_event=self._stop_event,
                        log=lambda m: self.after(0, lambda t=m: self.status_lbl.configure(text=t)),
                    )
                    msg = f"✓ Export สำเร็จ (Summary {res['summary_imported']} · Details {res['details_imported']} แถว)"
                self.after(0, lambda: self._on_fetch_done(msg))
            except Exception as exc:
                self.after(0, lambda e=exc: self._on_fetch_done(f"ผิดพลาด: {e}", error=True))
            finally:
                store.close()

        threading.Thread(target=worker, daemon=True).start()

    def _on_fetch_done(self, msg: str, error: bool = False) -> None:
        self._busy = False
        self.fetch_btn.configure(state="normal")
        self.status_lbl.configure(text=msg)
        if error:
            messagebox.showerror("Work Order (#2)", msg)
        self.refresh_view()

    def _import_file(self) -> None:
        path = filedialog.askopenfilename(
            title="เลือกไฟล์ CSV / Excel ที่ Export จาก Work Order (#2)",
            filetypes=[("CSV / Excel", "*.csv *.xlsx *.xlsm"), ("All files", "*.*")],
        )
        if not path:
            return
        raw = Path(path).read_bytes()
        wbs = (self.wbs_var.get() or "IEE").strip() or "IEE"
        store = self._store()
        try:
            if path.lower().endswith((".xlsx", ".xlsm")):
                s_rows, d_rows = work_order.parse_work_order_xlsx_bytes(raw, default_wbs=wbs)
                s_cnt = store.upsert_summary(s_rows)
                d_cnt = store.upsert_details(d_rows)
            else:
                kind, rows = work_order.parse_work_order_csv_bytes(raw, default_wbs=wbs)
                s_cnt = store.upsert_summary(rows) if kind == "summary" else 0
                d_cnt = store.upsert_details(rows) if kind == "details" else 0
            self.status_lbl.configure(text=f"✓ นำเข้าแล้ว (Summary {s_cnt} · Details {d_cnt})")
            self.refresh_view()
        finally:
            store.close()

    def _export_excel(self) -> None:
        wbs = (self.wbs_var.get() or "").strip()
        proc = self._selected_process()
        trk = (self.trk_var.get() or "").strip()
        q = (self.query_var.get() or "").strip()
        store = self._store()
        try:
            data = store.search(wbs=wbs, process=proc, tracking_no=trk, query=q, limit=5000)
            summary_data = store.summarize(wbs=wbs, process=proc, tracking_no=trk)
        finally:
            store.close()

        out_dir = Path(self.app.cfg.get("out_folder") or Path.cwd()) / "WorkOrderExport"
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        target = work_order.export_work_orders_xlsx(
            summary_data,
            data["summary_rows"],
            data["details_rows"],
            out_dir / f"work_order_{wbs or 'ALL'}_{ts}.xlsx",
        )
        self.status_lbl.configure(text=f"✓ บันทึก Excel: {target.name}")
        messagebox.showinfo("Export Excel", f"ส่งออกไฟล์เรียบร้อย:\n{target}")

    def refresh_view(self) -> None:
        wbs = (self.wbs_var.get() or "").strip()
        proc = self._selected_process()
        trk = (self.trk_var.get() or "").strip()
        q = (self.query_var.get() or "").strip()

        store = self._store()
        try:
            sum_data = store.summarize(wbs=wbs, process=proc, tracking_no=trk)
            search_data = store.search(wbs=wbs, process=proc, tracking_no=trk, query=q, limit=100)
        finally:
            store.close()

        kpi = sum_data["kpi"]
        self.kpi_trk.configure(text=f"{kpi['total_tracking_nos']:,}")
        self.kpi_qty.configure(text=f"{kpi['total_quantity']:,}")
        self.kpi_ok.configure(text=f"{kpi['total_balance_ok']:,}")
        self.kpi_ng.configure(text=f"{kpi['total_balance_ng']:,}")

        lines = [
            "=== สรุปแยกตาม PROCESS ===",
            f"{'PROCESS':<24} {'TRACKING':>8} {'LOTS':>6} {'QUANTITY':>10} {'OK':>10} {'NG':>8} {'%':>6}",
            "-" * 78,
        ]
        for p in sum_data["by_process"]:
            lines.append(
                f"{p['process']:<24} {p['tracking_count']:>8} {p['lots']:>6} "
                f"{p['quantity']:>10,} {p['balance_ok']:>10,} {p['balance_ng']:>8,} {p['share_pct']:>5.1f}%"
            )

        lines.append("")
        lines.append(f"=== ค้นหาข้อมูล WORK ORDER SUMMARY ({search_data['summary_total']} แถว) ===")
        lines.append(f"{'WBS':<6} {'MATERIAL':<12} {'TRACKING NO':<13} {'PROCESS':<22} {'LOTS':>5} {'QTY':>8} {'UPDATED':<12}")
        lines.append("-" * 84)
        for r in search_data["summary_rows"]:
            lines.append(
                f"{r['wbs']:<6} {r['material']:<12} {r['tracking_no']:<13} "
                f"{r['process']:<22} {r['lots']:>5} {r['quantity']:>8,} {r['updated_date']:<12}"
            )

        lines.append("")
        lines.append(f"=== ค้นหาข้อมูล WORK ORDER DETAILS ({search_data['details_total']} แถว) ===")
        lines.append(f"{'TRACKING NO':<13} {'PROCESS':<22} {'LOT':<12} {'BALANCE':<14} {'UPDATED':<12}")
        lines.append("-" * 78)
        for r in search_data["details_rows"]:
            lines.append(
                f"{r['tracking_no']:<13} {r['process']:<22} {r['lot']:<12} {r['balance']:<14} {r['updated_date']:<12}"
            )

        self.output_box.delete("1.0", "end")
        self.output_box.insert("1.0", "\n".join(lines))
