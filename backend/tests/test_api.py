"""HTTP 层冒烟测试。

不依赖 pytest/httpx：用 uvicorn 在后台线程启动应用，标准库 urllib 发请求。
"""

import json
import threading
import time
import unittest
import urllib.error
import urllib.request

import uvicorn

from tests import base

from app.db.indexes import OUTBOX_COLLECTION  # noqa: E402
from app.db.mongodb import mongodb  # noqa: E402


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.main import app

        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=0,
            log_level="warning",
            lifespan="on"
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

    # ------------------------------------------------------------------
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
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    # ------------------------------------------------------------------
    def test_health_and_live(self):
        status, payload = self._request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(payload["code"], 200)
        self.assertEqual(payload["data"]["mongodb"]["status"], "connected")
        self.assertEqual(
            payload["data"]["vastbase"]["status"], "not_configured"
        )

        status, payload = self._request("GET", "/api/health/live")
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["status"], "alive")

        status, payload = self._request("GET", "/api/health/ready")
        self.assertEqual(status, 200)

    def test_openapi_document_available(self):
        status, payload = self._request("GET", "/openapi.json")
        self.assertEqual(status, 200)
        self.assertIn("/api/curves", payload["paths"])
        self.assertIn("/api/templates", payload["paths"])
        self.assertIn("/api/health", payload["paths"])

    def test_curve_crud_flow(self):
        status, payload = self._request(
            "POST", "/api/curves", base.curve_payload()
        )
        self.assertEqual(status, 201)
        self.assertEqual(payload["code"], 200)
        doc_id = payload["data"]["id"]

        registration = payload["data"]["reference_registration"]
        self.assertEqual(registration["status"], "queued")
        self.assertEqual(
            registration["reason"], "vastbase_not_configured"
        )

        status, payload = self._request(
            "POST", "/api/curves", base.curve_payload()
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["data"]["duplicate"])
        self.assertEqual(
            payload["data"]["reference_registration"]["status"], "queued"
        )
        self.assertEqual(
            mongodb.get_collection(OUTBOX_COLLECTION).count_documents({}), 1
        )

        status, payload = self._request(
            "GET", "/api/curves/%s?max_points=2" % doc_id
        )
        self.assertEqual(status, 200)
        data = payload["data"]
        self.assertTrue(data["downsampled"])
        self.assertEqual(data["original_point_count"], 3)
        self.assertEqual(len(data["points"]), 2)

        status, payload = self._request(
            "GET", "/api/cells/FC-TEST-000001/curves?include_analysis=true"
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["total"], 1)
        self.assertAlmostEqual(
            payload["data"]["curves"][0]["analysis"]["integral"]["net_ah"],
            10.0,
            places=4
        )

        status, payload = self._request(
            "GET", "/api/curves/%s/analysis" % doc_id
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["analysis"]["point_count"], 3)

        status, payload = self._request(
            "PATCH", "/api/curves/%s" % doc_id,
            {"step_status": "ABORTED"}
        )
        self.assertEqual(status, 200)

        status, payload = self._request("GET", "/api/curves?page=1&page_size=10")
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["total"], 1)
        self.assertNotIn("points", payload["data"]["items"][0])

    def test_delete_is_blocked_by_pending_reference_registration(self):
        _, payload = self._request(
            "POST", "/api/curves", base.curve_payload()
        )
        doc_id = payload["data"]["id"]
        self.assertEqual(
            payload["data"]["reference_registration"]["status"], "queued"
        )

        status, payload = self._request("DELETE", "/api/curves/%s" % doc_id)
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], 4006)
        self.assertEqual(payload["details"]["outbox_status"], "PENDING")

        status, _ = self._request("GET", "/api/curves/%s" % doc_id)
        self.assertEqual(status, 200)

        status, payload = self._request(
            "POST", "/api/curves/%s/archive" % doc_id
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["data"]["archived"])

    def test_duplicate_create_retries_reference_registration(self):
        _, payload = self._request(
            "POST", "/api/curves", base.curve_payload()
        )
        doc_id = payload["data"]["id"]

        # 模拟历史漏登记：清掉 outbox 后再次提交同一业务键
        base.assert_safe_database(mongodb.get_database().name)
        mongodb.get_collection(OUTBOX_COLLECTION).delete_many({})
        self.assertEqual(
            mongodb.get_collection(OUTBOX_COLLECTION).count_documents({}), 0
        )

        status, payload = self._request(
            "POST", "/api/curves", base.curve_payload()
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["data"]["duplicate"])
        self.assertEqual(payload["data"]["id"], doc_id)
        self.assertEqual(
            payload["data"]["reference_registration"]["status"], "queued"
        )
        self.assertEqual(
            mongodb.get_collection(OUTBOX_COLLECTION).count_documents({}), 1
        )

    def test_reference_registration_queues_without_vastbase(self):
        _, payload = self._request(
            "POST", "/api/curves", base.curve_payload()
        )
        doc_id = payload["data"]["id"]
        self.assertEqual(
            payload["data"]["reference_registration"]["status"], "queued"
        )

        status, payload = self._request(
            "POST", "/api/curve-refs", {"mongo_doc_id": doc_id}
        )
        self.assertEqual(status, 202)
        self.assertEqual(payload["data"]["status"], "queued")
        self.assertEqual(
            payload["data"]["reason"], "vastbase_not_configured"
        )

        status, payload = self._request("GET", "/api/curve-refs/pending")
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["pending_all"], 1)

        status, payload = self._request("GET", "/api/curve-refs/tasks/%s" % doc_id)
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["status"], "PENDING")

        status, payload = self._request("POST", "/api/curve-refs/retry")
        self.assertEqual(status, 503)
        self.assertEqual(payload["code"], 5031)

    def test_validation_error_envelope(self):
        status, payload = self._request(
            "POST", "/api/curves",
            base.curve_payload(process_type="FORMING")
        )
        self.assertEqual(status, 422)
        self.assertEqual(payload["code"], 4001)
        self.assertIn("details", payload)

        status, payload = self._request(
            "GET", "/api/curves/not-an-object-id"
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload["code"], 4000)

        status, payload = self._request(
            "GET", "/api/curves/0123456789abcdef01234567"
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["code"], 4004)

    def test_template_version_flow(self):
        status, payload = self._request(
            "POST", "/api/templates", base.template_payload()
        )
        self.assertEqual(status, 201)
        self.assertEqual(payload["data"]["version"], 1)

        status, payload = self._request(
            "GET", "/api/templates/active?template_code=TPL-LFP-001"
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["code"], 4004)

        status, payload = self._request(
            "PUT",
            "/api/templates/TPL-LFP-001/versions/1/activate"
        )
        self.assertEqual(status, 200)

        status, payload = self._request(
            "GET", "/api/templates/active?template_code=TPL-LFP-001"
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["version"], 1)
        self.assertEqual(len(payload["data"]["steps"]), 2)

        status, payload = self._request(
            "GET", "/api/templates?latest_only=true"
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["total"], 1)


if __name__ == "__main__":
    unittest.main()
