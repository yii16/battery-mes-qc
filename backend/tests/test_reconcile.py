"""reconcile 检查/补偿测试（测试库 + Fake Vastbase）。"""

import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest import mock

from tests import base

from app.db.vastbase import vastbase
from app.services.batch_ref_service import BatchReferenceService
from app.services.curve_service import CurveService
from scripts import reconcile_curve_refs


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


def _fake_items(documents, status="registered", code=None, error=None):
    return [
        {
            "index": doc["index"],
            "mongo_doc_id": doc["mongo_doc_id"],
            "business_key": {
                "cell_code": doc.get("cell_code"),
                "process_type": doc.get("process_type"),
                "step_no": doc.get("step_no"),
                "bind_id": doc.get("bind_id")
            },
            "status": status,
            "curve_ref_id": 700 + doc["index"] if status == "registered" else None,
            "outbox_id": None,
            "error_code": code,
            "error": error
        }
        for doc in documents
    ]


class ReconcileTest(unittest.TestCase):
    def setUp(self):
        db = base.mongodb.get_database()
        base.assert_safe_database(db.name)
        db["cell_step_curves"].delete_many({})
        db["curve_ref_outbox"].delete_many({})
        self.docs = []

    def _create(self, cell, bind):
        created = CurveService.create_curve(base.curve_payload(
            cell_code=cell, batch_no="BATCH-RECON-001", bind_id=bind
        ))
        self.docs.append(created)
        return created

    def test_reconcile_default_is_read_only(self):
        self._create("FC-RECON-000001", 7101)
        self._create("FC-RECON-000002", 7102)
        refs = []

        with mock.patch.object(
            vastbase, "is_configured", return_value=True
        ), mock.patch.object(
            vastbase, "query_all", side_effect=lambda *args, **kwargs: list(refs)
        ):
            report = BatchReferenceService().reconcile(
                batch_no="BATCH-RECON-001", apply=False
            )

        self.assertFalse(report["applied"])
        self.assertEqual(report["before"]["counts"]["missing_refs"], 2)
        self.assertEqual(report["before"]["counts"]["dangling_refs"], 0)
        self.assertEqual(report["before"]["counts"]["key_mismatch"], 0)
        self.assertEqual(len(refs), 0)
        self.assertEqual(
            base.mongodb.get_collection("curve_ref_outbox").count_documents({}),
            0
        )

    def test_reconcile_apply_registers_missing(self):
        self._create("FC-RECON-000003", 7103)
        refs = []

        def fake_register(documents, allow_fallback=True):
            items = _fake_items(documents)
            for doc in documents:
                refs.append({
                    "curve_ref_id": 700 + doc["index"],
                    "mongo_doc_id": doc["mongo_doc_id"],
                    "bind_id": doc["bind_id"],
                    "process_type": doc["process_type"],
                    "step_no": doc["step_no"]
                })
            return items

        with mock.patch.object(
            vastbase, "is_configured", return_value=True
        ), mock.patch.object(
            vastbase, "query_all", side_effect=lambda *args, **kwargs: list(refs)
        ), mock.patch.object(
            BatchReferenceService, "_register_chunk", side_effect=fake_register
        ):
            report = BatchReferenceService().reconcile(
                batch_no="BATCH-RECON-001", apply=True
            )

        self.assertTrue(report["applied"])
        self.assertEqual(report["registration"]["registered"], 1)
        self.assertEqual(report["before"]["counts"]["missing_refs"], 1)
        self.assertEqual(report["after"]["counts"]["missing_refs"], 0)
        self.assertEqual(len(refs), 1)

    def test_reconcile_reports_dangling_and_mismatch(self):
        first = self._create("FC-RECON-000004", 7104)
        self._create("FC-RECON-000005", 7105)
        refs = [
            {
                "curve_ref_id": 801,
                "mongo_doc_id": first["id"],
                "bind_id": 9999,
                "process_type": "FORMATION",
                "step_no": 1
            },
            {
                "curve_ref_id": 802,
                "mongo_doc_id": "0123456789abcdef01234567",
                "bind_id": 7106,
                "process_type": "FORMATION",
                "step_no": 1
            }
        ]

        with mock.patch.object(
            vastbase, "is_configured", return_value=True
        ), mock.patch.object(
            vastbase, "query_all", side_effect=lambda *args, **kwargs: list(refs)
        ):
            report = BatchReferenceService().reconcile(
                batch_no="BATCH-RECON-001", apply=False
            )

        self.assertEqual(report["before"]["counts"]["missing_refs"], 1)
        self.assertEqual(report["before"]["counts"]["dangling_refs"], 1)
        self.assertEqual(report["before"]["counts"]["key_mismatch"], 1)
        self.assertEqual(refs[0]["mongo_doc_id"], first["id"])

    def test_reconcile_conflict_does_not_overwrite(self):
        self._create("FC-RECON-000006", 7106)
        refs = []

        def conflicting(documents, allow_fallback=True):
            return _fake_items(
                documents, status="error", code=4009,
                error="business key conflict"
            )

        with mock.patch.object(
            vastbase, "is_configured", return_value=True
        ), mock.patch.object(
            vastbase, "query_all", side_effect=lambda *args, **kwargs: list(refs)
        ), mock.patch.object(
            BatchReferenceService, "_register_chunk", side_effect=conflicting
        ):
            report = BatchReferenceService().reconcile(
                batch_no="BATCH-RECON-001", apply=True
            )

        self.assertEqual(report["registration"]["errors"], 1)
        self.assertEqual(report["after"]["counts"]["missing_refs"], 1)
        self.assertEqual(len(refs), 0)

    def test_reconcile_cli_json_read_only(self):
        self._create("FC-RECON-000007", 7107)
        refs = []

        with mock.patch.object(
            vastbase, "is_configured", return_value=True
        ), mock.patch.object(
            vastbase, "query_all", side_effect=lambda *args, **kwargs: list(refs)
        ):
            buffer = StringIO()
            with redirect_stdout(buffer):
                code = reconcile_curve_refs.main([
                    "--batch-no", "BATCH-RECON-001", "--json"
                ])

        payload = json.loads(buffer.getvalue())
        self.assertEqual(code, 1)
        self.assertFalse(payload["applied"])
        self.assertEqual(payload["before"]["counts"]["missing_refs"], 1)
        self.assertEqual(
            base.mongodb.get_collection("curve_ref_outbox").count_documents({}),
            0
        )


if __name__ == "__main__":
    unittest.main()
