"""批量曲线 API 测试（唯一测试库 + Fake Vastbase）。

不访问共享 Vastbase：base.setup_test_db() 将 Vastbase 视为未配置；
成功/部分/冲突场景通过 mock BatchReferenceService._register_chunk 模拟。
"""

import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

import uvicorn

from tests import base

from app.db.indexes import OUTBOX_COLLECTION
from app.db.mongodb import mongodb
from app.services.batch_ref_service import BatchReferenceService


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


def _business_key(document):
    return {
        "cell_code": document.get("cell_code"),
        "process_type": document.get("process_type"),
        "step_no": document.get("step_no"),
        "bind_id": document.get("bind_id")
    }


def _fake_items(documents, status, error=None, code=None):
    return [
        {
            "index": document["index"],
            "mongo_doc_id": document["mongo_doc_id"],
            "business_key": _business_key(document),
            "status": status,
            "curve_ref_id": 1000 + document["index"]
            if status == "registered" else None,
            "outbox_id": None,
            "error_code": code,
            "error": error
        }
        for document in documents
    ]


class BatchApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.main import app

        config = uvicorn.Config(
            app, host="127.0.0.1", port=0,
            log_level="warning", lifespan="on"
        )
        cls.server = uvicorn.Server(config)
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()

        deadline = time.time() + 30
        while not cls.server.started and time.time() < deadline:
            time.sleep(0.05)
        if not cls.server.started:
            raise RuntimeError("uvicorn 未能启动")

        cls.port = cls.server.servers[0].sockets[0].getsockname()[1]
        cls.base_url = "http://127.0.0.1:%d" % cls.port

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(timeout=10)

    def setUp(self):
        base.clear_collections()

    def _request(self, method, path, body=None):
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers=headers
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    @staticmethod
    def _batch_body(count=2, register_refs=True):
        curves = [
            base.curve_payload(
                cell_code="FC-BAPI-%06d" % index,
                bind_id=10000 + index
            )
            for index in range(count)
        ]
        return {
            "curves": curves,
            "overwrite": False,
            "register_refs": register_refs
        }

    def test_batch_create_auto_registers(self):
        with mock.patch.object(
            BatchReferenceService, "_register_chunk",
            side_effect=lambda documents, allow_fallback=True:
                _fake_items(documents, "registered")
        ):
            status, payload = self._request(
                "POST", "/api/curves/batch", self._batch_body()
            )

        self.assertEqual(status, 200)
        data = payload["data"]
        self.assertEqual(data["created"], 2)
        registration = data["reference_registration"]
        self.assertEqual(registration["status"], "all_registered")
        self.assertEqual(registration["registered"], 2)
        self.assertEqual(len(registration["items"]), 2)
        self.assertTrue(all(
            item["reference_registration"]["status"] == "registered"
            for item in data["items"]
        ))
        self.assertEqual(
            mongodb.get_collection(OUTBOX_COLLECTION).count_documents({}), 0
        )

    def test_batch_create_register_refs_false(self):
        def should_not_run(documents, allow_fallback=True):
            raise AssertionError("register_refs=false 不应调用登记")

        with mock.patch.object(
            BatchReferenceService, "_register_chunk",
            side_effect=should_not_run
        ):
            status, payload = self._request(
                "POST", "/api/curves/batch",
                self._batch_body(register_refs=False)
            )

        self.assertEqual(status, 200)
        data = payload["data"]
        self.assertEqual(data["created"], 2)
        self.assertEqual(
            data["reference_registration"]["status"], "disabled"
        )
        self.assertEqual(
            mongodb.get_collection(OUTBOX_COLLECTION).count_documents({}), 0
        )

    def test_skipped_existing_documents_still_register(self):
        # 先关闭登记写入两条
        status, payload = self._request(
            "POST", "/api/curves/batch",
            self._batch_body(register_refs=False)
        )
        self.assertEqual(status, 200)
        ids = [item["mongo_doc_id"] for item in payload["data"]["items"]]

        # 重复提交：MongoDB skipped，但仍应尝试登记
        with mock.patch.object(
            BatchReferenceService, "_register_chunk",
            side_effect=lambda documents, allow_fallback=True:
                _fake_items(documents, "registered")
        ):
            status, payload = self._request(
                "POST", "/api/curves/batch", self._batch_body()
            )

        self.assertEqual(status, 200)
        data = payload["data"]
        self.assertEqual(data["skipped"], 2)
        self.assertEqual(data["created"], 0)
        self.assertEqual(
            data["reference_registration"]["registered"], 2
        )
        self.assertEqual(
            [item["mongo_doc_id"] for item in data["items"]], ids
        )

    def test_batch_register_all_success(self):
        _, payload = self._request(
            "POST", "/api/curves/batch",
            self._batch_body(register_refs=False)
        )
        ids = [item["mongo_doc_id"] for item in payload["data"]["items"]]

        with mock.patch.object(
            BatchReferenceService, "_register_chunk",
            side_effect=lambda documents, allow_fallback=True:
                _fake_items(documents, "registered")
        ):
            status, payload = self._request(
                "POST", "/api/curve-refs/batch",
                {"mongo_doc_ids": ids}
            )

        self.assertEqual(status, 200)
        data = payload["data"]
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["registered"], 2)
        self.assertEqual(data["queued"], 0)
        self.assertEqual(data["errors"], 0)

    def test_batch_register_partial_success(self):
        _, payload = self._request(
            "POST", "/api/curves/batch",
            self._batch_body(register_refs=False)
        )
        ids = [item["mongo_doc_id"] for item in payload["data"]["items"]]

        def partial(documents, allow_fallback=True):
            items = _fake_items(documents, "registered")
            items[1] = {
                "index": documents[1]["index"],
                "mongo_doc_id": documents[1]["mongo_doc_id"],
                "business_key": _business_key(documents[1]),
                "status": "error",
                "curve_ref_id": None,
                "outbox_id": None,
                "error_code": 4009,
                "error": "business conflict"
            }
            return items

        with mock.patch.object(
            BatchReferenceService, "_register_chunk", side_effect=partial
        ):
            status, payload = self._request(
                "POST", "/api/curve-refs/batch",
                {"mongo_doc_ids": ids}
            )

        self.assertEqual(status, 200)
        data = payload["data"]
        self.assertEqual(data["registered"], 1)
        self.assertEqual(data["errors"], 1)
        self.assertEqual(data["items"][0]["status"], "registered")
        self.assertEqual(data["items"][1]["status"], "error")
        self.assertEqual(data["items"][1]["error_code"], 4009)

    def test_batch_register_conflict_does_not_queue(self):
        _, payload = self._request(
            "POST", "/api/curves/batch",
            self._batch_body(register_refs=False)
        )
        ids = [item["mongo_doc_id"] for item in payload["data"]["items"]]

        with mock.patch.object(
            BatchReferenceService, "_register_chunk",
            side_effect=lambda documents, allow_fallback=True:
                _fake_items(documents, "error", "conflict", 4009)
        ):
            status, payload = self._request(
                "POST", "/api/curve-refs/batch",
                {"mongo_doc_ids": ids}
            )

        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["errors"], 2)
        self.assertEqual(
            mongodb.get_collection(OUTBOX_COLLECTION).count_documents({}), 0
        )

    def test_batch_register_missing_document(self):
        status, payload = self._request(
            "POST", "/api/curve-refs/batch",
            {"mongo_doc_ids": ["0123456789abcdef01234567"]}
        )

        self.assertEqual(status, 200)
        data = payload["data"]
        self.assertEqual(data["errors"], 1)
        self.assertEqual(data["items"][0]["error_code"], 4004)

    def test_batch_create_unavailable_returns_202(self):
        # 不使用 mock：base 将 Vastbase 视为未配置，批量创建后登记进入 outbox
        status, payload = self._request(
            "POST", "/api/curves/batch", self._batch_body()
        )
        self.assertEqual(status, 202)
        data = payload["data"]
        self.assertEqual(data["created"], 2)
        self.assertEqual(data["reference_registration"]["queued"], 2)
        self.assertEqual(
            mongodb.get_collection(OUTBOX_COLLECTION).count_documents(
                {"status": "PENDING"}
            ),
            2
        )

    def test_batch_register_unavailable_queues_outbox(self):
        _, payload = self._request(
            "POST", "/api/curves/batch",
            self._batch_body(register_refs=False)
        )
        ids = [item["mongo_doc_id"] for item in payload["data"]["items"]]

        # 不使用 mock：base 将 Vastbase 视为未配置，登记进入 outbox
        status, payload = self._request(
            "POST", "/api/curve-refs/batch",
            {"mongo_doc_ids": ids}
        )

        self.assertEqual(status, 202)
        data = payload["data"]
        self.assertEqual(data["queued"], 2)
        self.assertEqual(
            mongodb.get_collection(OUTBOX_COLLECTION).count_documents(
                {"status": "PENDING"}
            ),
            2
        )

    def test_batch_register_limit_500(self):
        ids = ["%024x" % (index + 1) for index in range(501)]
        status, payload = self._request(
            "POST", "/api/curve-refs/batch",
            {"mongo_doc_ids": ids}
        )
        self.assertEqual(status, 422)
        self.assertEqual(payload["code"], 4001)

    def test_batch_invalid_params(self):
        status, payload = self._request(
            "POST", "/api/curve-refs/batch",
            {"mongo_doc_ids": []}
        )
        self.assertEqual(status, 422)
        self.assertEqual(payload["code"], 4001)

        status, payload = self._request(
            "POST", "/api/curves/batch",
            {
                "curves": [base.curve_payload(process_type="FORMING")],
                "register_refs": True
            }
        )
        self.assertEqual(status, 422)
        self.assertEqual(payload["code"], 4001)

    def test_single_endpoints_unchanged(self):
        status, payload = self._request(
            "POST", "/api/curves", base.curve_payload()
        )
        self.assertEqual(status, 201)
        self.assertTrue(payload["data"]["created"])
        self.assertEqual(
            payload["data"]["reference_registration"]["status"], "queued"
        )

        doc_id = payload["data"]["id"]
        status, payload = self._request(
            "POST", "/api/curve-refs",
            {"mongo_doc_id": doc_id}
        )
        self.assertEqual(status, 202)
        self.assertEqual(payload["data"]["status"], "queued")


if __name__ == "__main__":
    unittest.main()
