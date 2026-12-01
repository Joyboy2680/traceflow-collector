import threading
from pathlib import Path

import pytest

from core import fetcher


def test_load_config_sanitizes_and_saves(tmp_path: Path):
    cfg, path = fetcher.load_config(tmp_path)
    assert path.exists()
    assert cfg["mode"] == "browser"
    assert cfg["max_retries"] == 2

    # เขียนค่าผิดปกติลงไฟล์แล้วโหลดใหม่
    path.write_text('{"days_back": -5, "wbs_filter": "IEE, 19005419", "unknown_key": 99}', encoding="utf-8")
    reloaded, _ = fetcher.load_config(tmp_path)
    assert reloaded["days_back"] == 1
    assert reloaded["wbs_filter"] == ["IEE", "19005419"]
    assert "unknown_key" not in reloaded


def test_mock_fetch_deterministic_and_not_found(tmp_path: Path):
    cfg, _ = fetcher.load_config(tmp_path)
    cfg["delay_seconds"] = 0
    cfg["mode"] = "mock"

    r1, sk1, h1 = fetcher.fetch("1001234567", cfg)
    r2, sk2, h2 = fetcher.fetch("1001234567", cfg)
    assert r1 == r2 and h1 == h2 and sk1 == sk2
    assert r1 and all(x["wbs"] == "19005419" for x in r1 + h1)

    r_nf, sk_nf, h_nf = fetcher.fetch("NOTFOUND_999", cfg)
    assert r_nf == [] and sk_nf == [] and h_nf == []


def test_stop_event_cancels_session(tmp_path: Path):
    cfg, _ = fetcher.load_config(tmp_path)
    cfg["mode"] = "mock"
    cfg["delay_seconds"] = 0

    stop = threading.Event()
    stop.set()
    with fetcher.open_session(cfg, stop_event=stop) as search:
        with pytest.raises(fetcher.Cancelled):
            search("1001234567")


def test_panel_and_assembly_mock_expands_serials(tmp_path: Path):
    cfg, _ = fetcher.load_config(tmp_path)
    cfg["mode"] = "mock"
    cfg["delay_seconds"] = 0

    rows, _, hist = fetcher.fetch("[)>06DEMO0001TEST00000001", cfg, field="serialAssy")
    sns = {r["serial"] for r in rows}
    assert sns and "[)>06DEMO0001TEST00000001" not in sns
    assert {h["serial"] for h in hist} == sns
