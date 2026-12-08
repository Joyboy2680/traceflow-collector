"""ทดสอบป้องกันบั๊ก UI (Tkinter / CustomTkinter) ก่อนคอมไพล์เป็น .exe"""

import ast
import os
import platform
import tkinter as tk
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_all_ctk_font_sizes_are_integers():
    """Tkinter Font รับเฉพาะ size แบบจำนวนเต็ม (int) ห้ามใส่ทศนิยมเช่น 11.5 หรือ 12.5"""
    files = [ROOT / "app.py", *sorted((ROOT / "core").glob("*.py"))]
    bad: list[str] = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name != "CTkFont":
                continue
            for kw in node.keywords:
                if kw.arg == "size" and isinstance(kw.value, ast.Constant):
                    if isinstance(kw.value.value, float):
                        bad.append(f"{path.name}:{node.lineno} size={kw.value.value}")
    assert not bad, f"พบขนาดฟอนต์ทศนิยมที่จะทำให้ Tkinter ล่ม: {bad}"


def test_desktop_gui_instantiation_when_display_available(monkeypatch, tmp_path):
    """ทดสอบสร้างหน้าต่างจริง (App + LoginWindow + สลับครบทุกเมนู) บนเครื่องที่มีหน้าจอ (เช่น Windows CI)"""
    if platform.system() != "Windows" and not os.environ.get("DISPLAY"):
        pytest.skip("Headless Linux without DISPLAY")

    import app as desktop_app
    from core import config, cred_store

    # แยกไฟล์ตั้งค่าและไฟล์รหัสผ่านไปยังโฟลเดอร์ชั่วคราว และใช้พอร์ตชั่วคราว
    monkeypatch.setattr(config, "PATH", tmp_path / "settings.json")
    monkeypatch.setattr(cred_store, "CRED_PATH", tmp_path / "credentials.dpapi")
    monkeypatch.setitem(config.DEFAULTS, "mobile_server_autostart", False)

    try:
        win = desktop_app.App(ask_login=False)
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable: {exc}")

    try:
        win.withdraw()
        for nav_key in (
            "tracking",
            "🏭 Trace Record",
            "🔧 Rework 13 ขั้น",
            "🛠 Cancel SN",
            "🔬 Trace Analysis",
            "mobile",
        ):
            win._switch_nav(nav_key)
            win.update_idletasks()
        login = desktop_app.LoginWindow(win)
        login.update_idletasks()
        login.destroy()
    finally:
        win._on_close()
