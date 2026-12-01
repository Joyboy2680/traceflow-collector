"""อ่านเลข Serial / Panel Serial / Serial Assembly จากไฟล์ .txt หรือข้อความที่วาง

ทุกช่องสามารถมีตัวเลข ตัวอักษร หรืออักขระพิเศษได้
เช่น 110700000000000001 หรือ [)>06DEMO0001TEST00000001
จึงคงข้อมูลทั้งบรรทัดโดยตัดเฉพาะช่องว่างหัวท้ายและบรรทัดว่าง
"""

from pathlib import Path

ENCODINGS = ("utf-8-sig", "utf-8", "cp874", "tis-620", "latin-1")


def read_text(path: str | Path) -> str:
    """อ่านไฟล์ข้อความโดยรองรับหลาย encoding (รวมไฟล์ไทย cp874/tis-620)"""
    raw = Path(path).read_bytes()
    for enc in ENCODINGS:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_text_with_stats(text: str) -> tuple[list[str], int]:
    """แยกข้อความเป็นรายการบรรทัดที่ไม่ซ้ำ คงลำดับเดิม พร้อมคืนจำนวนบรรทัดที่ซ้ำ"""
    raw_lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    unique = list(dict.fromkeys(raw_lines))
    duplicates = len(raw_lines) - len(unique)
    return unique, duplicates


def parse_text(text: str) -> list[str]:
    """แยกข้อความเป็นรายการบรรทัดที่ไม่ซ้ำ คงลำดับเดิม"""
    unique, _ = parse_text_with_stats(text)
    return unique


def parse_lines_with_stats(path: str | Path) -> tuple[list[str], int]:
    """อ่านไฟล์ .txt เป็นรายการที่ไม่ซ้ำพร้อมจำนวนรายการซ้ำที่ตัดออก"""
    return parse_text_with_stats(read_text(path))


def parse_lines(path: str | Path) -> list[str]:
    """อ่านไฟล์ .txt บรรทัดละ 1 ตัว ตัดซ้ำโดยคงลำดับเดิม"""
    return parse_text(read_text(path))
