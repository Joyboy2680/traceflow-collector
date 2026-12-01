from pathlib import Path

from core import config, txt_reader


def test_parse_lines_preserves_order_and_special_chars(tmp_path: Path):
    p = tmp_path / "serials.txt"
    p.write_text(
        "\n[)>06DEMO0001TEST00000001\n"
        " 110700000000000001 \n"
        "110700000000000001\n"
        "ABC-123\n",
        encoding="utf-8-sig",
    )
    lines, dupes = txt_reader.parse_lines_with_stats(p)
    assert lines == [
        "[)>06DEMO0001TEST00000001",
        "110700000000000001",
        "ABC-123",
    ]
    assert dupes == 1
    assert txt_reader.parse_lines(p) == lines


def test_read_text_cp874_thai_encoding(tmp_path: Path):
    p = tmp_path / "thai.txt"
    p.write_bytes("SN-001\nบอร์ด-002\n".encode("cp874"))
    assert txt_reader.parse_lines(p) == ["SN-001", "บอร์ด-002"]


def test_config_tray_sizes_roundtrip(tmp_path: Path):
    cfg_path = tmp_path / "settings.json"
    parsed = config.parse_tray_sizes_text("PCB=24, Radome=18, Module=12, bad=0, nope")
    assert parsed == {"PCB": 24, "Radome": 18, "Module": 12}

    cfg = config.load(cfg_path)
    cfg["tray_sizes"] = parsed
    cfg["tray"] = "Module"
    cfg["research_mode"] = "fail"
    cfg["headless_search"] = True
    config.save(cfg, cfg_path)

    reloaded = config.load(cfg_path)
    assert reloaded["tray_sizes"] == parsed
    assert reloaded["tray"] == "Module"
    assert reloaded["research_mode"] == "fail"
    assert reloaded["headless_search"] is True
