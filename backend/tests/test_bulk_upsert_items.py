"""bulk_upsert 逐条 items 返回测试（测试库，不访问 Vastbase）。"""

import unittest

from tests import base

from app.db.mongodb import mongodb
from app.services.curve_service import CurveService


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


class BulkUpsertItemsTest(unittest.TestCase):
    def setUp(self):
        base.clear_collections()

    def test_items_created_skipped_updated(self):
        curves = [
            base.curve_payload(cell_code="FC-ITEM-000001", bind_id=8001),
            base.curve_payload(cell_code="FC-ITEM-000002", bind_id=8002),
        ]

        first = CurveService.bulk_upsert(curves)
        self.assertEqual(first["created"], 2)
        self.assertEqual(len(first["items"]), 2)
        self.assertTrue(all(item["action"] == "created" for item in first["items"]))
        self.assertTrue(all(item["mongo_doc_id"] for item in first["items"]))
        self.assertEqual(
            first["items"][0]["business_key"],
            {
                "cell_code": "FC-ITEM-000001",
                "process_type": "FORMATION",
                "step_no": 1,
                "bind_id": 8001
            }
        )

        collection = CurveService.get_collection()
        db_ids = {str(doc["_id"]) for doc in collection.find({})}
        self.assertEqual(
            {item["mongo_doc_id"] for item in first["items"]}, db_ids
        )

        second = CurveService.bulk_upsert(curves)
        self.assertEqual(second["skipped"], 2)
        self.assertTrue(all(item["action"] == "skipped" for item in second["items"]))
        self.assertEqual(
            [item["mongo_doc_id"] for item in first["items"]],
            [item["mongo_doc_id"] for item in second["items"]]
        )

        changed = base.curve_payload(
            cell_code="FC-ITEM-000001",
            bind_id=8001,
            points=[
                {"elapsed_s": 0, "voltage_v": 3.1,
                 "current_a": 5.0, "temperature_c": 24.0},
                {"elapsed_s": 1, "voltage_v": 3.2,
                 "current_a": 5.0, "temperature_c": 25.0}
            ]
        )
        third = CurveService.bulk_upsert([changed], overwrite=True)
        self.assertEqual(third["updated"], 1)
        self.assertEqual(third["items"][0]["action"], "updated")
        self.assertEqual(
            third["items"][0]["mongo_doc_id"],
            first["items"][0]["mongo_doc_id"]
        )

    def test_invalid_item_is_reported_without_id(self):
        result = CurveService.bulk_upsert([
            base.curve_payload(cell_code="FC-ITEM-000003", bind_id=8003),
            base.curve_payload(
                cell_code="FC-ITEM-000004",
                bind_id=8004,
                process_type="FORMING"
            )
        ])

        self.assertEqual(result["created"], 1)
        self.assertEqual(result["invalid"], 1)
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["items"][1]["action"], "invalid")
        self.assertIsNone(result["items"][1]["mongo_doc_id"])
        self.assertTrue(result["items"][1]["error"])
        self.assertEqual(
            result["items"][1]["business_key"]["cell_code"],
            "FC-ITEM-000004"
        )


if __name__ == "__main__":
    unittest.main()
