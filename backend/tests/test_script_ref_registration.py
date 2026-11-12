"""造数/导入脚本的批量引用登记测试（测试库 + Fake Vastbase）。"""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from tests import base
from tests.fixtures import sample_identities

from app.db.indexes import CURVE_COLLECTION, OUTBOX_COLLECTION
from app.db.mongodb import mongodb
from app.services.batch_ref_service import BatchReferenceService
from scripts import generate_curves, generate_templates, import_curves


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


def _clear_curve_data():
    db = mongodb.get_database()
    base.assert_safe_database(db.name)
    db[CURVE_COLLECTION].delete_many({})
    db[OUTBOX_COLLECTION].delete_many({})


def _fake_registered(documents, allow_fallback=True):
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
            "status": "registered",
            "curve_ref_id": 500 + doc["index"],
            "outbox_id": None,
            "error_code": None,
            "error": None
        }
        for doc in documents
    ]


class ScriptRegistrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        generate_templates.generate(apply=True)

    def setUp(self):
        _clear_curve_data()

    def test_generate_dry_run_writes_nothing(self):
        identity = sample_identities()[0]
        plan = generate_curves.build_plan([identity])
        previews = generate_curves.preview_documents(plan, limit=1)

        self.assertEqual(len(previews), 1)
        self.assertEqual(
            mongodb.get_collection(CURVE_COLLECTION).count_documents({}), 0
        )
        self.assertEqual(
            mongodb.get_collection(OUTBOX_COLLECTION).count_documents({}), 0
        )

    def test_generate_apply_auto_registers_and_repeat_is_idempotent(self):
        identity = sample_identities()[0]
        plan = generate_curves.build_plan([identity])

        with mock.patch.object(
            BatchReferenceService, "_register_chunk",
            side_effect=_fake_registered
        ):
            first = generate_curves.apply_plan(plan)

        self.assertEqual(first["created"], 10)
        self.assertEqual(first["registered"], 10)
        self.assertEqual(first["queued"], 0)
        self.assertEqual(
            mongodb.get_collection(CURVE_COLLECTION).count_documents({}), 10
        )
        self.assertEqual(
            mongodb.get_collection(OUTBOX_COLLECTION).count_documents({}), 0
        )

        second_plan = generate_curves.build_plan([identity])
        self.assertEqual(second_plan["summary"]["docs_to_create"], 0)
        with mock.patch.object(
            BatchReferenceService, "_register_chunk",
            side_effect=_fake_registered
        ):
            second = generate_curves.apply_plan(second_plan)

        self.assertEqual(second["created"], 0)
        self.assertEqual(second["registered"], 10)
        self.assertEqual(
            mongodb.get_collection(CURVE_COLLECTION).count_documents({}), 10
        )

    def test_generate_skip_ref_registration(self):
        identity = sample_identities()[0]
        plan = generate_curves.build_plan([identity])
        result = generate_curves.apply_plan(plan, register_refs=False)

        self.assertEqual(result["created"], 10)
        self.assertEqual(result["registered"], 0)
        self.assertEqual(
            mongodb.get_collection(OUTBOX_COLLECTION).count_documents({}), 0
        )

    def test_import_apply_auto_registers_and_repeat(self):
        documents = [
            base.curve_payload(cell_code="FC-SCRIPT-000001", bind_id=7201),
            base.curve_payload(cell_code="FC-SCRIPT-000002", bind_id=7202)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "curves.jsonl")
            with io.open(path, "w", encoding="utf-8") as handle:
                for document in documents:
                    handle.write(json.dumps(document, ensure_ascii=False) + "\n")

            loaded = import_curves.curve_data.load_curve_file(path)
            self.assertEqual(len(loaded["documents"]), 2)
            with mock.patch.object(
                BatchReferenceService, "_register_chunk",
                side_effect=_fake_registered
            ):
                first = import_curves.import_documents(loaded["documents"])
                second = import_curves.import_documents(loaded["documents"])

            self.assertEqual(first["created"], 2)
            self.assertEqual(first["registered"], 2)
            self.assertEqual(second["created"], 0)
            self.assertEqual(second["skipped"], 2)
            self.assertEqual(second["registered"], 2)
            self.assertEqual(
                mongodb.get_collection(CURVE_COLLECTION).count_documents({}), 2
            )
            self.assertEqual(
                mongodb.get_collection(OUTBOX_COLLECTION).count_documents({}), 0
            )

    def test_import_dry_run_writes_nothing(self):
        document = base.curve_payload(cell_code="FC-SCRIPT-000003", bind_id=7203)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "curves.json")
            with io.open(path, "w", encoding="utf-8") as handle:
                json.dump([document], handle, ensure_ascii=False)

            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = import_curves.main(["--input", path, "--json"])

        self.assertEqual(code, 0)
        payload = json.loads(buffer.getvalue())
        self.assertFalse(payload["applied"])
        self.assertEqual(
            mongodb.get_collection(CURVE_COLLECTION).count_documents({}), 0
        )
        self.assertEqual(
            mongodb.get_collection(OUTBOX_COLLECTION).count_documents({}), 0
        )

    def test_import_vastbase_unavailable_queues_outbox(self):
        document = base.curve_payload(cell_code="FC-SCRIPT-000004", bind_id=7204)
        result = import_curves.import_documents([document])

        self.assertEqual(result["created"], 1)
        self.assertEqual(result["queued"], 1)
        self.assertEqual(
            mongodb.get_collection(OUTBOX_COLLECTION).count_documents(
                {"status": "PENDING"}
            ),
            1
        )


if __name__ == "__main__":
    unittest.main()
