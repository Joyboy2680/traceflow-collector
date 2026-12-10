import tempfile
import unittest
from pathlib import Path

try:
    from fastapi.testclient import TestClient
    from web_server import create_app
except Exception:
    TestClient = None  # type: ignore[assignment]
    create_app = None  # type: ignore[assignment]

from core import work_order


class TestWorkOrder(unittest.TestCase):
    def test_parse_summary_and_details_csv(self):
        summary_csv = (
            "WBS,Material,Material Description,Tracking No,Process,Lots,Quantity,Updated Date\n"
            "IEE,1611-00027,01-900437-00-00,2701040002,EOL PRINT,1,\"1,076\",2026-12-09\n"
        ).encode("utf-8")
        kind, rows = work_order.parse_work_order_csv_bytes(summary_csv)
        self.assertEqual(kind, "summary")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["wbs"], "IEE")
        self.assertEqual(rows[0]["quantity"], 1076)

        details_csv = (
            "Tracking No,Process,Lot,Balance,Updated Date\n"
            "2701040002,FINAL,0025,33 / 40,2026-12-09\n"
        ).encode("utf-8")
        kind2, rows2 = work_order.parse_work_order_csv_bytes(details_csv, default_wbs="IEE")
        self.assertEqual(kind2, "details")
        self.assertEqual(len(rows2), 1)
        self.assertEqual(rows2[0]["balance_ok"], 33)
        self.assertEqual(rows2[0]["balance_ng"], 40)

    def test_store_search_and_summarize(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = work_order.WorkOrderStore(tmp)
            try:
                s_rows, d_rows = work_order.generate_mock_work_orders(wbs="IEE")
                self.assertEqual(store.upsert_summary(s_rows), len(s_rows))
                self.assertEqual(store.upsert_details(d_rows), len(d_rows))

                res = store.search(wbs="IEE", process="EOL PRINT")
                self.assertGreaterEqual(res["summary_total"], 1)
                self.assertTrue(all(r["process"] == "EOL PRINT" for r in res["summary_rows"]))

                summary = store.summarize(wbs="IEE")
                self.assertEqual(summary["kpi"]["total_tracking_nos"], 2)
                self.assertGreater(summary["kpi"]["total_quantity"], 0)
                self.assertGreater(len(summary["by_process"]), 0)

                csv_text = work_order.export_work_orders_csv_text(res["summary_rows"], res["details_rows"])
                self.assertIn("EOL PRINT", csv_text)
            finally:
                store.close()

    @unittest.skipIf(TestClient is None, "httpx not installed for FastAPI TestClient")
    def test_web_api_work_order_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(data_dir=Path(tmp))
            try:
                with TestClient(app) as client:
                    # Import CSV
                    csv_payload = (
                        "WBS,Material,Material Description,Tracking No,Process,Lots,Quantity,Updated Date\n"
                        "IEE,1611-00027,01-900437-00-00,2701040002,EOL PRINT,1,1076,2026-12-09\n"
                        "IEE,1611-00027,01-900437-00-00,2701040002,FINAL,25,990,2026-12-09\n"
                    ).encode("utf-8")
                    r_imp = client.post(
                        "/api/work-orders/import?wbs=IEE",
                        files={"file": ("summary.csv", csv_payload, "text/csv")},
                    )
                    self.assertEqual(r_imp.status_code, 200)
                    self.assertEqual(r_imp.json()["summary_imported"], 2)

                    # Search
                    r_search = client.get("/api/work-orders", params={"wbs": "IEE", "process": "FINAL"})
                    self.assertEqual(r_search.status_code, 200)
                    self.assertEqual(r_search.json()["summary_total"], 1)

                    # Summary
                    r_sum = client.get("/api/work-orders/summary", params={"wbs": "IEE"})
                    self.assertEqual(r_sum.status_code, 200)
                    self.assertEqual(r_sum.json()["kpi"]["total_quantity"], 2066)

                    # Export CSV
                    r_exp = client.get("/api/work-orders/export/csv", params={"wbs": "IEE"})
                    self.assertEqual(r_exp.status_code, 200)
                    self.assertIn("2701040002", r_exp.text)
            finally:
                app.state.tf.close()


if __name__ == "__main__":
    unittest.main()
