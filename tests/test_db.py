import threading
from pathlib import Path

from core.db import Database


def test_chunked_queries_over_1500_items(tmp_path: Path):
    db = Database(tmp_path)
    nums = [f"SN{i:06d}" for i in range(1600)]
    now = "2026-09-01 10:00:00"
    with db._lock:
        db.conn.executemany(
            "INSERT INTO searches (number, first_seen, last_searched, status, result_count, note) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (n, now, now, "done", 1, None)
                if i < 1200
                else (n, now, now, "not_found", 0, "ไม่มีข้อมูล")
                if i < 1400
                else (n, now, None, "pending", 0, None)
                for i, n in enumerate(nums)
            ],
        )
        db.conn.executemany(
            "INSERT INTO results (number, model, tracking, process, result, extra, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(n, "M1", "T1", "ICT", "Pass", "{}", now) for n in nums[:1200]],
        )
        db.conn.commit()

    known = db.known_numbers(nums)
    assert len(known) == 1200

    res = db.results_for(nums)
    assert len(res) == 1200

    missing = db.missing_details(nums)
    assert len(missing) == 400
    assert sum(1 for m in missing if m["status"] == "not_found") == 200
    assert sum(1 for m in missing if m["status"] == "pending") == 200
    db.close()


def test_pending_modes_new_fail_all(tmp_path: Path):
    db = Database(tmp_path)
    nums = ["S_PASS", "S_FAIL", "S_NOTFOUND", "S_ERR", "S_NEW"]
    db.register(nums)

    db.add_results("S_PASS", [{"serial": "S_PASS", "model": "M", "tracking": "T", "process": "ICT", "result": "Pass"}])
    db.mark("S_PASS", "done", 1)

    db.add_results("S_FAIL", [{"serial": "S_FAIL", "model": "M", "tracking": "T", "process": "ICT", "result": "Fail"}])
    db.mark("S_FAIL", "done", 1)

    db.mark("S_NOTFOUND", "not_found", 0, "ไม่พบ")
    db.mark("S_ERR", "error", 0, "timeout")

    assert db.pending_for(nums, mode="new") == ["S_NOTFOUND", "S_ERR", "S_NEW"]
    assert db.pending_for(nums, mode="fail") == ["S_FAIL", "S_NOTFOUND", "S_ERR", "S_NEW"]
    assert db.pending_for(nums, mode="all") == nums
    db.close()


def test_thread_safety_and_backup(tmp_path: Path):
    db = Database(tmp_path)
    errors = []

    def writer(worker_id: int):
        try:
            for i in range(40):
                sn = f"W{worker_id}_{i}"
                db.register([sn])
                db.add_results(
                    sn,
                    [{"serial": sn, "model": "M1", "tracking": "T1", "process": "FINAL", "result": "Pass"}],
                )
                db.add_history(
                    sn,
                    [
                        {
                            "id": worker_id * 1000 + i,
                            "model": "M1",
                            "tracking": "T1",
                            "process": "FINAL",
                            "result": "Pass",
                            "station": "ST1",
                            "lot": "20260901",
                            "at": "2026-09-01 10:00:00",
                            "symptom": "",
                        }
                    ],
                )
                db.mark(sn, "done", 1)
        except Exception as exc:
            errors.append(exc)

    def reader():
        try:
            for _ in range(40):
                _ = db.stats()
                _ = db.results_for()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(w,)) for w in range(3)]
    threads.append(threading.Thread(target=reader))
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Thread safety errors: {errors}"
    assert db.stats()["searched"] == 120

    bak = db.backup()
    assert bak.exists() and bak.stat().st_size > 0
    db.close()


def test_save_search_result_atomic(tmp_path: Path):
    db = Database(tmp_path)
    records = [
        {"serial": "SN-A", "model": "M1", "tracking": "T1", "process": "ICT", "result": "Pass", "station": "ST1"},
        {"serial": "SN-B", "model": "M1", "tracking": "T1", "process": "ICT", "result": "Fail", "station": "ST2"},
    ]
    history = [
        {"id": 101, "serial": "SN-A", "model": "M1", "tracking": "T1", "process": "ICT", "result": "Pass", "station": "ST1", "lot": "L1", "at": "2026-09-01 09:00:00", "symptom": ""},
        {"id": 102, "serial": "SN-B", "model": "M1", "tracking": "T1", "process": "ICT", "result": "Fail", "station": "ST2", "lot": "L1", "at": "2026-09-01 09:05:00", "symptom": "OPEN"},
    ]
    serials = db.save_search_result("PANEL-001", records, history)
    assert serials == ["SN-A", "SN-B"]
    assert db.known_numbers(["PANEL-001", "SN-A", "SN-B"]) == {"PANEL-001", "SN-A", "SN-B"}
    assert db.lookup_map(["PANEL-001"]) == {"PANEL-001": ["SN-A", "SN-B"]}
    assert len(db.results_for(["PANEL-001"])) == 2
    assert len(db.history_for(["PANEL-001"])) == 2
    assert db.failed_queries(["PANEL-001"]) == {"PANEL-001"}
    db.close()
