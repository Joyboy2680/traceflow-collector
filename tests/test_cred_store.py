"""ทดสอบการจัดเก็บชื่อผู้ใช้และรหัสผ่านแบบเข้ารหัส (core.cred_store)"""

from __future__ import annotations

from pathlib import Path

from core import cred_store


def test_save_load_clear_credentials_roundtrip(tmp_path: Path):
    store_file = tmp_path / "credentials.dpapi"
    assert cred_store.load_credentials(store_file) is None

    cred_store.save_credentials("demo_operator", "S3cr3t!Pass", store_file)
    assert store_file.exists()
    # ต้องไม่เก็บรหัสผ่านแบบข้อความธรรมดาในไฟล์
    raw_text = store_file.read_text(encoding="utf-8")
    assert "S3cr3t!Pass" not in raw_text

    loaded = cred_store.load_credentials(store_file)
    assert loaded == ("demo_operator", "S3cr3t!Pass")

    cred_store.clear_credentials(store_file)
    assert not store_file.exists()
    assert cred_store.load_credentials(store_file) is None


def test_corrupted_credentials_file_returns_none(tmp_path: Path):
    store_file = tmp_path / "credentials.dpapi"
    store_file.write_text("{not valid json", encoding="utf-8")
    assert cred_store.load_credentials(store_file) is None
