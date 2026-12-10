"""จัดเก็บชื่อผู้ใช้และรหัสผ่านแบบเข้ารหัสเฉพาะเครื่อง (Windows DPAPI)

- บน Windows ใช้ CryptProtectData / CryptUnprotectData (ผูกกับบัญชีผู้ใช้ Windows ปัจจุบัน)
  จึงไม่สามารถนำไฟล์ไปเปิดอ่านเป็นข้อความธรรมดาหรือนำไปใช้บนเครื่องอื่นได้
- บันทึกเฉพาะเมื่อผู้ใช้ติ๊ก "จำชื่อผู้ใช้และรหัสผ่าน" เท่านั้น และล้างออกได้ทันที
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import platform
from pathlib import Path

from core import config

CRED_PATH = config.APP_DIR / "credentials.dpapi"


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


_CRYPTPROTECT_UI_FORBIDDEN = 0x01


def _dpapi_protect(data: bytes) -> bytes:
    """เข้ารหัสข้อมูลด้วย Windows DPAPI (CurrentUser scope)"""
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_wchar_p,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_buf = ctypes.create_string_buffer(data, len(data))
    in_blob = _DataBlob(len(data), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DataBlob()

    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "TraceFlowCollector",
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    ):
        raise OSError("Windows DPAPI CryptProtectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    """ถอดรหัสข้อมูลที่เข้ารหัสด้วย Windows DPAPI"""
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(ctypes.c_wchar_p),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_buf = ctypes.create_string_buffer(data, len(data))
    in_blob = _DataBlob(len(data), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DataBlob()

    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    ):
        raise OSError("Windows DPAPI CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(out_blob.pbData)


def save_credentials(username: str, password: str, path: Path | None = None) -> None:
    """บันทึกชื่อผู้ใช้และรหัสผ่านแบบเข้ารหัสลงไฟล์เฉพาะเครื่อง"""
    target = Path(path) if path else CRED_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = password.encode("utf-8")
    if platform.system() == "Windows":
        protected = _dpapi_protect(raw)
        scheme = "dpapi"
    else:
        # fallback สำหรับทดสอบบน Linux/macOS (ตั้งสิทธิ์อ่านเขียนเฉพาะเจ้าของไฟล์ 0600)
        protected = bytes(b ^ 0x5A for b in raw)
        scheme = "local"

    payload = {
        "username": username.strip(),
        "scheme": scheme,
        "secret": base64.b64encode(protected).decode("ascii"),
    }
    raw_json = json.dumps(payload, ensure_ascii=False)
    tmp = target.with_suffix(".tmp")
    try:
        tmp.write_text(raw_json, encoding="utf-8")
        if platform.system() != "Windows":
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        tmp.replace(target)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        target.write_text(raw_json, encoding="utf-8")


def load_credentials(path: Path | None = None) -> tuple[str, str] | None:
    """อ่านชื่อผู้ใช้และรหัสผ่านที่บันทึกไว้ (คืน None หากไม่มีหรือถอดรหัสไม่ได้)"""
    target = Path(path) if path else CRED_PATH
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        username = str(data.get("username") or "").strip()
        scheme = str(data.get("scheme") or "")
        blob = base64.b64decode(str(data.get("secret") or ""))
        if not username or not blob:
            return None
        if scheme == "dpapi":
            if platform.system() != "Windows":
                return None
            password = _dpapi_unprotect(blob).decode("utf-8")
        elif scheme == "local":
            password = bytes(b ^ 0x5A for b in blob).decode("utf-8")
        else:
            return None
        return username, password
    except Exception:
        return None


def clear_credentials(path: Path | None = None) -> None:
    """ลบไฟล์รหัสผ่านที่จำไว้บนเครื่อง"""
    target = Path(path) if path else CRED_PATH
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass
