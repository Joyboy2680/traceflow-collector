"""จัดการค่าตั้งต้นของโปรแกรม (settings.json)

เก็บเฉพาะการตั้งค่าการใช้งานและชื่อผู้ใช้ (ไม่บันทึกรหัสผ่านลงไฟล์)
"""

import json
import os
import sys
import tempfile
from pathlib import Path

# ตอนแพ็กเป็น .exe ให้เก็บไฟล์ตั้งค่าข้างไฟล์ .exe (ไม่ใช่โฟลเดอร์ชั่วคราวของ PyInstaller)
APP_DIR = (
    Path(sys.executable).parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)
PATH = APP_DIR / "settings.json"


def local_browser_profile_dir(name: str = "browser_profile") -> Path:
    """คืนโฟลเดอร์สำหรับ Chrome profile โดยใช้ LocalAppData เมื่อโปรแกรมอยู่บน Network/UNC เพื่อความเร็ว"""
    app_str = str(APP_DIR)
    if app_str.startswith("\\\\") or app_str.startswith("//"):
        base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "TraceFlowCollector"
        base.mkdir(parents=True, exist_ok=True)
        return base / name
    return APP_DIR / name

DEFAULT_TRAY_SIZES = {
    "PCB": 24,
    "Radome": 18,
}

DEFAULTS = {
    "username": "",          # จำเฉพาะชื่อผู้ใช้ รหัสผ่านอยู่ในหน่วยความจำเท่านั้น
    "txt_file": "",
    "out_folder": "",
    "search_field": "serial",  # serial / panelSerial / serialAssy
    "tray": "PCB",
    "tray_sizes": dict(DEFAULT_TRAY_SIZES),
    "view_process": "",        # PROCESS ที่เจาะดู ("" = ไม่เจาะ)
    "research_mode": "new",    # new / fail / all
    "headless_search": False,  # ซ่อนหน้าต่าง Chrome ระหว่างค้นหา
    "appearance": "light",     # light (ขาว-ฟ้าใส) / dark (Slate Sky)
    "mobile_server_autostart": True,  # เปิด Mobile Server อัตโนมัติทันทีเมื่อเปิดโปรแกรม
    "mobile_server_port": 8000,       # พอร์ต Mobile Server
    "mobile_server_https": True,      # เปิด HTTPS เพื่อรองรับแอป Android และกล้องมือถือ
}


def normalize_tray_sizes(raw) -> dict[str, int]:
    """ตรวจสอบและทำความสะอาดขนาดถาดให้เป็น {ชื่อถาด: จำนวนบวก} เสมอ"""
    cleaned: dict[str, int] = {}
    if isinstance(raw, dict):
        for name, size in raw.items():
            key = str(name).strip()
            try:
                val = int(size)
            except (TypeError, ValueError):
                continue
            if key and val > 0:
                cleaned[key] = val
    return cleaned or dict(DEFAULT_TRAY_SIZES)


def parse_tray_sizes_text(text: str) -> dict[str, int]:
    """แปลงข้อความรูปแบบ 'PCB=24, Radome=18' เป็น dict ขนาดถาด"""
    result: dict[str, int] = {}
    for part in str(text or "").replace("\n", ",").split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, raw_val = part.split("=", 1)
        name = name.strip()
        try:
            val = int(raw_val.strip())
        except ValueError:
            continue
        if name and val > 0:
            result[name] = val
    return result or dict(DEFAULT_TRAY_SIZES)


def format_tray_sizes_text(tray_sizes: dict[str, int]) -> str:
    """แปลง dict ขนาดถาดเป็นข้อความสำหรับแสดงในหน้าตั้งค่า"""
    return ", ".join(f"{k}={v}" for k, v in normalize_tray_sizes(tray_sizes).items())


def load(path: Path | None = None) -> dict:
    """โหลด settings.json พร้อมผสานค่าเริ่มต้นอย่างปลอดภัย"""
    target = Path(path) if path else PATH
    cfg = dict(DEFAULTS)
    cfg["tray_sizes"] = dict(DEFAULT_TRAY_SIZES)
    if target.exists():
        try:
            saved = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for key in DEFAULTS:
                    if key in saved:
                        cfg[key] = saved[key]
        except (json.JSONDecodeError, OSError):
            pass  # ไฟล์เสีย -> ใช้ค่าเริ่มต้นแทน
    cfg["tray_sizes"] = normalize_tray_sizes(cfg.get("tray_sizes"))
    if cfg["tray"] not in cfg["tray_sizes"]:
        cfg["tray"] = next(iter(cfg["tray_sizes"]))
    if cfg["research_mode"] not in ("new", "fail", "all"):
        cfg["research_mode"] = "new"
    if cfg["appearance"] not in ("dark", "light", "system"):
        cfg["appearance"] = "light"
    try:
        port = int(cfg.get("mobile_server_port", 8000))
        cfg["mobile_server_port"] = port if 1 <= port <= 65535 else 8000
    except (TypeError, ValueError):
        cfg["mobile_server_port"] = 8000
    cfg["mobile_server_autostart"] = bool(cfg.get("mobile_server_autostart", True))
    cfg["mobile_server_https"] = bool(cfg.get("mobile_server_https", True))
    return cfg


def safe_write_text(target: Path, text: str, encoding: str = "utf-8") -> Path:
    """เขียนไฟล์อย่างปลอดภัย รองรับทั้งดิสก์เครื่องและ Network Share (UNC/SMB ที่ os.replace อาจติด WinError 1251)"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        tmp.write_text(text, encoding=encoding)
        tmp.replace(target)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        target.write_text(text, encoding=encoding)
    return target


def save(cfg: dict, path: Path | None = None) -> Path:
    """บันทึก settings.json แบบปลอดภัย (รองรับทั้ง Local และ Network Share)"""
    target = Path(path) if path else PATH
    clean = {k: cfg.get(k, v) for k, v in DEFAULTS.items()}
    clean["tray_sizes"] = normalize_tray_sizes(clean.get("tray_sizes"))
    payload = json.dumps(clean, indent=2, ensure_ascii=False)
    return safe_write_text(target, payload)
