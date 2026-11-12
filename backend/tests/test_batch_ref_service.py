"""BatchReferenceService 编排测试（Fake Vastbase，测试库）。

不访问共享 Vastbase：通过 mock `_register_chunk` 模拟分块结果，
只验证分块、逐条结果、Outbox 状态流转与冲突分类。
真实 SQL 由 opt-in 真库测试覆盖。
"""

import unittest
from unittest import mock

from tests import base

from app.core.errors import AppError
from app.services.batch_ref_service import BatchReferenceService
from app.services.curve_service import CurveService
from app.services.outbox_service import OutboxService


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


def _document(doc_id, index=0, cell=None):
    return {
        "index": index,
        "mongo_doc_id": str(doc_id),
        "cell_code": cell or "FC-BATCH-SVC-000001",
        "batch_no": "BATCH-SVC-001",
        "bind_id": 9001,
        "process_type": "FORMATION",
        "step_no": 1,
        "step_name": "批量登记测试"
    }


def _item(document, status, ref_id=None, error=None, code=None):
    return {
        "index": document["index"],
        "mongo_doc_id": document["mongo_doc_id"],
        "business_key": {
            "cell_code": document["cell_code"],
            "process_type": document["process_type"],
            "step_no": document["step_no"],
            "bind_id": document["bind_id"]
        },
        "status": status,
        "curve_ref_id": ref_id,
        "outbox_id": None,
        "error_code": code,
        "error": error
    }


class BatchReferenceServiceTest(unittest.TestCase):
    def setUp(self):
        base.clear_collections()
        self.service = BatchReferenceService()

    def test_registered_items_and_no_new_outbox(self):
        documents = [_document("a" * 24, 0)]

        def fake_chunk(chunk, allow_fallback=True):
            return [_item(doc, "registered", ref_id=101) for doc in chunk]

        with mock.patch.object(
            BatchReferenceService, "_register_chunk", side_effect=fake_chunk
        ):
            result = self.service.register_documents(documents)

        self.assertEqual(result["total"], 1)
        self.assertEqual(result["registered"], 1)
        self.assertEqual(result["queued"], 0)
        self.assertEqual(result["errors"], 0)
        self.assertEqual(result["items"][0]["curve_ref_id"], 101)
        self.assertIsNone(OutboxService.get_by_doc("a" * 24))

    def test_queued_items_create_pending_outbox(self):
        documents = [_document("b" * 24, 0)]

        def fake_chunk(chunk, allow_fallback=True):
            return [_item(doc, "queued", error="connection down") for doc in chunk]

        with mock.patch.object(
            BatchReferenceService, "_register_chunk", side_effect=fake_chunk
        ):
            result = self.service.register_documents(documents)

        self.assertEqual(result["queued"], 1)
        task = OutboxService.get_by_doc("b" * 24)
        self.assertEqual(task["status"], "PENDING")
        self.assertEqual(result["items"][0]["outbox_id"], task["id"])

    def test_permanent_error_does_not_create_outbox(self):
        documents = [_document("c" * 24, 0)]

        def fake_chunk(chunk, allow_fallback=True):
            return [
                _item(doc, "error", error="business key conflict", code=4009)
                for doc in chunk
            ]

        with mock.patch.object(
            BatchReferenceService, "_register_chunk", side_effect=fake_chunk
        ):
            result = self.service.register_documents(documents)

        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["items"][0]["error_code"], 4009)
        self.assertIsNone(OutboxService.get_by_doc("c" * 24))

    def test_existing_pending_task_becomes_done(self):
        documents = [_document("d" * 24, 0)]
        OutboxService.enqueue(documents[0], "previous failure")

        def fake_chunk(chunk, allow_fallback=True):
            return [_item(doc, "registered", ref_id=202) for doc in chunk]

        with mock.patch.object(
            BatchReferenceService, "_register_chunk", side_effect=fake_chunk
        ):
            self.service.register_documents(documents)

        task = OutboxService.get_by_doc("d" * 24)
        self.assertEqual(task["status"], "DONE")
        self.assertEqual(task["curve_ref_id"], 202)

    def test_existing_pending_task_marked_failed_on_permanent_error(self):
        documents = [_document("e" * 24, 0)]
        OutboxService.enqueue(documents[0], "previous failure")

        def fake_chunk(chunk, allow_fallback=True):
            return [
                _item(doc, "error", error="invalid data", code=4001)
                for doc in chunk
            ]

        with mock.patch.object(
            BatchReferenceService, "_register_chunk", side_effect=fake_chunk
        ):
            self.service.register_documents(documents)

        task = OutboxService.get_by_doc("e" * 24)
        self.assertEqual(task["status"], "FAILED")

    def test_chunks_are_one_hundred(self):
        documents = [
            _document("%024x" % (index + 1), index)
            for index in range(120)
        ]
        calls = []

        def fake_chunk(chunk, allow_fallback=True):
            calls.append(len(chunk))
            return [
                _item(doc, "registered", ref_id=doc["index"] + 1)
                for doc in chunk
            ]

        with mock.patch.object(
            BatchReferenceService, "_register_chunk", side_effect=fake_chunk
        ):
            result = self.service.register_documents(documents)

        self.assertEqual(calls, [100, 20])
        self.assertEqual(result["chunks"], 2)
        self.assertEqual(result["registered"], 120)

    def test_normalization_error_returns_item_without_outbox(self):
        documents = [{
            "index": 0,
            "mongo_doc_id": "f" * 24,
            "bind_id": 9001,
            "process_type": "FORMING",
            "step_no": 1
        }]

        with mock.patch.object(
            BatchReferenceService, "_register_chunk",
            side_effect=AssertionError("不应调用 DB")
        ):
            result = self.service.register_documents(documents)

        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["items"][0]["error_code"], 4001)

    def test_register_by_ids_and_missing_id(self):
        created = CurveService.create_curve(base.curve_payload())
        missing = "0123456789abcdef01234567"

        def fake_chunk(chunk, allow_fallback=True):
            return [_item(doc, "registered", ref_id=303) for doc in chunk]

        with mock.patch.object(
            BatchReferenceService, "_register_chunk", side_effect=fake_chunk
        ):
            result = self.service.register_by_ids([created["id"], missing])

        self.assertEqual(result["total"], 2)
        self.assertEqual(result["registered"], 1)
        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["items"][0]["mongo_doc_id"], created["id"])
        self.assertEqual(result["items"][1]["mongo_doc_id"], missing)

    def test_more_than_max_batch_rejected(self):
        documents = [_document("%024x" % i, i) for i in range(501)]
        with self.assertRaises(AppError) as ctx:
            self.service.register_documents(documents)
        self.assertEqual(ctx.exception.code, 4001)


if __name__ == "__main__":
    unittest.main()
