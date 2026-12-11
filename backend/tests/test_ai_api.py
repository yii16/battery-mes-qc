"""AI 质量简报 HTTP 接口测试（uvicorn + urllib；不访问 Vastbase 与外部网络）。

覆盖 6 个端点的状态码、统一信封、身份与角色、参数校验、三种业务结果、
严格模式、限流、读取接口，以及响应中不出现只存库的字段。
采集层与身份查询用假函数替换；MongoDB 使用隔离测试库。
"""

import json
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from unittest import mock

import uvicorn

from app.ai import analysis, llm_client
from app.config import settings
from app.core.errors import not_found
from app.db.mongodb import mongodb
from app.services import ai_brief_service as svc
from app.services.quality_analysis_service import QualityAnalysisService
from tests import base
from tests.ai_fixtures import (
    BATCH_NO, FakeLLMClient, collected_fixture, result, valid_llm_output
)

USERS = {
    "USER-001": ("ADMIN", True),
    "USER-002": ("QC", True),
    "USER-003": ("LEADER", True),
    "USER-004": ("QC", False),
}
EMPTY_BATCH = "BATCH-EMPTY"
AI_PATHS = {
    "/api/ai/quality-analysis", "/api/ai/quality-report",
    "/api/ai/quality-report/latest", "/api/ai/quality-report/{brief_id}",
    "/api/ai/status"
}
BRIEF_KEYS = {
    "brief_id", "schema_version", "status", "scope", "generated_at",
    "requested_by", "data_hash", "kpi", "metrics", "findings",
    "evidence_limits", "narrative", "llm", "timings_ms", "cached", "persisted"
}


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


def lookup_user(sql, params=None):
    user_id = params[0]
    if user_id in USERS:
        role_code, active = USERS[user_id]
        return {"user_id": user_id, "is_active": active, "role_code": role_code}
    return None


def fake_collect(batch_no=None):
    if batch_no == EMPTY_BATCH:
        return collected_fixture(inspected=0, unqualified=0)
    if batch_no not in (None, BATCH_NO):
        raise not_found("批次不存在：%s" % batch_no)
    return collected_fixture()


def good_output():
    outcome = analysis.analyze(
        collected_fixture()["metrics"], analysis.AnalysisOptions()
    )
    return valid_llm_output(outcome["findings"], outcome["evidence_limits"])


class AiApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.main import app

        config = uvicorn.Config(
            app, host="127.0.0.1", port=0, log_level="warning", lifespan="on"
        )
        cls.server = uvicorn.Server(config)
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        deadline = time.time() + 30
        while not cls.server.started and time.time() < deadline:
            time.sleep(0.05)
        if not cls.server.started:
            raise RuntimeError("uvicorn 未能启动")
        cls.base_url = "http://127.0.0.1:%d" % cls.server.servers[0].sockets[0].getsockname()[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(timeout=10)

    def setUp(self):
        mongodb.get_collection(svc.AI_BRIEF_COLLECTION).delete_many({})
        svc.reset_runtime()
        for patcher in (
            mock.patch.object(QualityAnalysisService, "collect", fake_collect),
            mock.patch.object(svc.vastbase, "query_one", lookup_user)
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(svc.reset_runtime)
        self.enter(self.rules_only())

    # ------------------------------------------------------------------
    # 工具
    # ------------------------------------------------------------------
    def enter(self, context):
        """让一个上下文管理器在用例结束时退出。"""
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return context

    @staticmethod
    @contextmanager
    def rules_only(**extra):
        values = {"AI_ENABLED": False, "AI_API_KEY": "", "AI_MODEL": ""}
        values.update(extra)
        with mock.patch.multiple(settings, **values):
            yield

    @staticmethod
    @contextmanager
    def llm_online(client):
        with mock.patch.object(llm_client, "readiness", lambda: (True, None, None)), \
                mock.patch.multiple(
                    settings, AI_ENABLED=True, AI_MAX_RETRIES=1,
                    AI_MAX_REPAIRS=1), \
                mock.patch.object(llm_client, "create_client", lambda: client):
            yield

    def skip_persistence(self):
        return self.enter(mock.patch.object(
            svc.QualityBriefService, "_persist", lambda document: True
        ))

    def request(self, method, path, body=None, user_id="USER-001", raw_body=None):
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if raw_body is not None:
            data = raw_body.encode("utf-8")
            headers["Content-Type"] = "application/json"
        if user_id is not None:
            headers["X-User-Id"] = user_id
        request = urllib.request.Request(
            self.base_url + path, data=data, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                status = response.status
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            status = exc.code
            payload = json.loads(exc.read().decode("utf-8"))
        return status, payload

    def post(self, body=None, **extra):
        payload = {"scope": "batch", "batch_no": BATCH_NO}
        payload.update(body or {})
        return self.request("POST", "/api/ai/quality-report", payload, **extra)

    # ------------------------------------------------------------------
    # 生成接口
    # ------------------------------------------------------------------
    def test_routes_are_registered(self):
        status, payload = self.request("GET", "/openapi.json", user_id=None)
        self.assertEqual(status, 200)
        self.assertEqual(
            set(payload["paths"]) & AI_PATHS, AI_PATHS
        )

    def test_post_returns_fallback_brief_in_envelope(self):
        self.skip_persistence()
        status, payload = self.post()
        self.assertEqual(status, 200)
        self.assertEqual(payload["code"], 200)
        self.assertEqual(payload["msg"], "success")
        brief = payload["data"]
        self.assertEqual(set(brief), BRIEF_KEYS)
        self.assertEqual(brief["status"], "FALLBACK")
        self.assertEqual(brief["narrative"]["source"], "rules")
        self.assertEqual(brief["llm"]["status"], "disabled")
        self.assertEqual(brief["requested_by"], "USER-001")
        self.assertEqual(brief["scope"]["batch_no"], BATCH_NO)
        self.assertEqual(brief["schema_version"], 1)

    def test_post_global_scope(self):
        self.skip_persistence()
        status, payload = self.post({"scope": "global", "batch_no": None})
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["scope"]["type"], "global")
        self.assertIsNone(payload["data"]["scope"]["batch_no"])
        self.assertIn("全局范围内共 10000 颗",
                      payload["data"]["narrative"]["summary"])

    def test_post_without_suggestions(self):
        self.skip_persistence()
        _status, first = self.post({"include_suggestions": False})
        self.assertEqual(first["data"]["narrative"]["actions"], [])
        _status, second = self.post({"include_suggestions": False})
        self.assertTrue(second["data"]["cached"])

    def test_post_no_data_is_200_with_hint(self):
        self.skip_persistence()
        status, payload = self.post({"batch_no": EMPTY_BATCH})
        self.assertEqual(status, 200)
        brief = payload["data"]
        self.assertEqual(brief["status"], "NO_DATA")
        self.assertIsNone(brief["narrative"])
        self.assertIn("没有最终检测数据", brief["hint"])
        self.assertFalse(brief["persisted"])

    def test_post_unknown_batch_is_404(self):
        self.skip_persistence()
        status, payload = self.post({"batch_no": "BATCH-NOPE"})
        self.assertEqual(status, 404)
        self.assertEqual(payload["code"], 4004)
        self.assertEqual(payload["data"], {})
        self.assertIn("批次不存在", payload["msg"])

    def test_post_strict_mode_is_5032_when_model_unavailable(self):
        self.skip_persistence()
        self.enter(self.rules_only(AI_ENABLED=True))
        status, payload = self.post({"allow_fallback": False})
        self.assertEqual(status, 503)
        self.assertEqual(payload["code"], 5032)
        self.assertEqual(payload["details"], {"reason": "not_configured"})
        self.assertIn("AI 服务不可用", payload["msg"])

    def test_post_rate_limit_is_429(self):
        self.skip_persistence()
        self.enter(mock.patch.object(
            settings, "AI_BRIEF_RATE_LIMIT_PER_MINUTE", 2
        ))
        for _ in range(2):
            self.assertEqual(self.post({"force_refresh": True})[0], 200)
        status, payload = self.post({"force_refresh": True})
        self.assertEqual(status, 429)
        self.assertEqual(payload["code"], 4000)
        self.assertIn("过于频繁", payload["msg"])
        # 其他用户不受影响
        self.assertEqual(self.post({"force_refresh": True}, user_id="USER-002")[0], 200)

    def test_cached_response_is_marked(self):
        self.skip_persistence()
        _status, first = self.post({"force_refresh": True})
        _status, second = self.post()
        self.assertFalse(first["data"]["cached"])
        self.assertTrue(second["data"]["cached"])
        self.assertEqual(first["data"]["brief_id"], second["data"]["brief_id"])

    def test_post_with_model_returns_ok_brief(self):
        client = FakeLLMClient([result(good_output())])
        self.enter(self.llm_online(client))
        self.skip_persistence()
        status, payload = self.post({"force_refresh": True})
        self.assertEqual(status, 200)
        brief = payload["data"]
        self.assertEqual(brief["status"], "OK")
        self.assertEqual(brief["narrative"]["source"], "llm")
        self.assertEqual(brief["llm"]["status"], "ok")
        self.assertNotIn("raw_output", brief["llm"])
        self.assertNotIn("input_context", brief)

    # ------------------------------------------------------------------
    # 身份、角色、参数校验
    # ------------------------------------------------------------------
    def test_post_requires_user_header(self):
        self.skip_persistence()
        for label, options in (("缺失", {"user_id": None}), ("为空", {"user_id": ""})):
            status, payload = self.post(**options)
            self.assertEqual(status, 400, label)
            self.assertEqual(payload["code"], 4000, label)
            self.assertIn("X-User-Id", payload["msg"], label)

    def test_post_rejects_disallowed_role(self):
        self.skip_persistence()
        status, payload = self.post(user_id="USER-003")
        self.assertEqual(status, 403)
        self.assertEqual(payload["code"], 4003)
        self.assertEqual(payload["details"]["allowed_roles"], ["ADMIN", "QC"])
        self.assertEqual(payload["details"]["role_code"], "LEADER")

    def test_post_rejects_unknown_or_inactive_user(self):
        self.skip_persistence()
        for user_id in ("USER-999", "USER-004", "bad user id!"):
            status, payload = self.post(user_id=user_id)
            self.assertEqual(status, 400, user_id)
            self.assertEqual(payload["code"], 4000, user_id)

    def test_post_accepts_admin_and_qc(self):
        self.skip_persistence()
        for user_id in ("USER-001", "USER-002"):
            status, payload = self.post(
                {"force_refresh": True}, user_id=user_id
            )
            self.assertEqual(status, 200, user_id)
            self.assertEqual(payload["data"]["requested_by"], user_id)

    def test_post_validates_request_body(self):
        self.skip_persistence()
        cases = (
            ({"scope": "batch", "batch_no": None}, "batch_no"),
            ({"scope": "global", "batch_no": BATCH_NO}, "batch_no"),
            ({"scope": "daily"}, "scope"),
            ({"scope": "batch", "batch_no": "a" * 65}, "batch_no"),
            ({"scope": "batch", "batch_no": "bad batch!"}, "batch_no"),
            ({"scope": "batch", "batch_no": BATCH_NO, "extra": 1}, "extra"),
            ({"scope": "batch", "batch_no": BATCH_NO,
              "include_suggestions": "maybe"}, "include_suggestions"),
        )
        for body, field in cases:
            with self.subTest(body=body):
                status, payload = self.post(body)
                self.assertEqual(status, 422)
                self.assertEqual(payload["code"], 4001)
                self.assertEqual(payload["msg"], "请求参数校验失败")
                self.assertIn(field, json.dumps(payload["details"], ensure_ascii=False))

    def test_post_rejects_non_json_body(self):
        self.skip_persistence()
        status, payload = self.request(
            "POST", "/api/ai/quality-report", raw_body="not json"
        )
        self.assertEqual(status, 422)
        self.assertEqual(payload["code"], 4001)

    # ------------------------------------------------------------------
    # 读取接口
    # ------------------------------------------------------------------
    def test_latest_is_404_before_any_generation(self):
        status, payload = self.request(
            "GET", "/api/ai/quality-report/latest?scope=batch&batch_no=%s" % BATCH_NO,
            user_id=None
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["code"], 4004)
        self.assertIn("尚未生成", payload["msg"])

    def test_generated_brief_is_readable_without_llm_calls(self):
        status, generated = self.post({"force_refresh": True})
        self.assertEqual(status, 200)
        brief_id = generated["data"]["brief_id"]

        status, latest = self.request(
            "GET", "/api/ai/quality-report/latest?scope=batch&batch_no=%s" % BATCH_NO,
            user_id=None
        )
        self.assertEqual(status, 200)
        self.assertEqual(latest["data"]["brief_id"], brief_id)
        self.assertFalse(latest["data"]["cached"])
        self.assertTrue(latest["data"]["persisted"])
        self.assertEqual(set(latest["data"]), BRIEF_KEYS)

        status, single = self.request(
            "GET", "/api/ai/quality-report/%s" % brief_id, user_id=None
        )
        self.assertEqual(status, 200)
        self.assertEqual(single["data"]["brief_id"], brief_id)

        self.post({"force_refresh": True})
        status, page = self.request(
            "GET", "/api/ai/quality-report?page=1&page_size=1", user_id=None
        )
        self.assertEqual(status, 200)
        data = page["data"]
        self.assertEqual((data["page"], data["page_size"]), (1, 1))
        self.assertGreaterEqual(data["total"], 2)
        self.assertEqual(data["pages"], data["total"])
        self.assertEqual(set(data["items"][0]), {
            "brief_id", "scope", "status", "generated_at", "requested_by",
            "llm", "summary"
        })
        self.assertEqual(data["items"][0]["llm"]["status"], "disabled")

        status, filtered = self.request(
            "GET", "/api/ai/quality-report?batch_no=BATCH-NOPE", user_id=None
        )
        self.assertEqual(filtered["data"]["total"], 0)
        self.assertEqual(filtered["data"]["items"], [])

    def test_unknown_or_malformed_brief_id(self):
        self.skip_persistence()
        status, payload = self.request(
            "GET", "/api/ai/quality-report/QB-20261207-00000000", user_id=None
        )
        self.assertEqual((status, payload["code"]), (404, 4004))
        for brief_id in ("latest-x", "QB-20261207-zzzzzzzz", "1; DROP TABLE x"):
            status, payload = self.request(
                "GET", "/api/ai/quality-report/" + urllib.parse.quote(brief_id),
                user_id=None
            )
            self.assertEqual((status, payload["code"]), (422, 4001), brief_id)

    def test_scope_query_is_validated_on_get_routes(self):
        self.skip_persistence()
        for path in ("/api/ai/quality-report/latest",
                     "/api/ai/quality-analysis"):
            status, payload = self.request("GET", path + "?scope=batch",
                                           user_id=None)
            self.assertEqual((status, payload["code"]), (422, 4001), path)
            self.assertIn("batch_no", payload["msg"])
            status, payload = self.request(
                "GET", path + "?scope=global&batch_no=%s" % BATCH_NO,
                user_id=None
            )
            self.assertEqual((status, payload["code"]), (422, 4001), path)
            status, payload = self.request("GET", path + "?scope=week",
                                           user_id=None)
            self.assertEqual((status, payload["code"]), (422, 4001), path)

    def test_quality_analysis_returns_structured_input(self):
        status, payload = self.request(
            "GET", "/api/ai/quality-analysis?scope=batch&batch_no=%s" % BATCH_NO,
            user_id=None
        )
        self.assertEqual(status, 200)
        data = payload["data"]
        self.assertEqual(sorted(data), [
            "context", "context_chars", "data_hash", "evidence_limits",
            "findings", "generated_at", "kpi", "metrics", "scope",
            "status", "timings_ms", "trim_steps"
        ])
        self.assertEqual(data["status"], "OK")
        self.assertEqual(data["kpi"]["inspected_count"], 10000)
        self.assertTrue(data["findings"])
        self.assertEqual(
            mongodb.get_collection(svc.AI_BRIEF_COLLECTION).count_documents({}), 0
        )

    def test_quality_analysis_defaults_to_global(self):
        self.skip_persistence()
        status, payload = self.request(
            "GET", "/api/ai/quality-analysis", user_id=None
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["scope"]["type"], "global")

    def test_quality_analysis_unknown_batch_is_404(self):
        status, payload = self.request(
            "GET", "/api/ai/quality-analysis?scope=batch&batch_no=BATCH-NOPE",
            user_id=None
        )
        self.assertEqual((status, payload["code"]), (404, 4004))

    # ------------------------------------------------------------------
    # 状态接口
    # ------------------------------------------------------------------
    def test_status_reports_rules_only_without_leaking_secrets(self):
        self.enter(self.rules_only(
            AI_ENABLED=True, AI_API_KEY="sk-test-secret-1234",
            AI_BASE_URL="https://api.example.com/v1"
        ))
        status, payload = self.request("GET", "/api/ai/status", user_id=None)
        self.assertEqual(status, 200)
        data = payload["data"]
        self.assertEqual(sorted(data), [
            "allowed_roles", "base_url_host", "budget_seconds", "configured",
            "enabled", "json_mode", "mode", "model", "problems", "provider",
            "timeout_seconds"
        ])
        self.assertFalse(data["configured"])
        self.assertEqual(data["mode"], "rules_only")
        self.assertEqual(data["base_url_host"], "api.example.com")
        self.assertEqual(data["allowed_roles"], ["ADMIN", "QC"])
        self.assertTrue(data["problems"])
        self.assertNotIn("sk-test-secret-1234", json.dumps(payload))

    def test_status_probe_is_opt_in_and_validated(self):
        recorder = mock.Mock(return_value=(200, b"{}"))
        self.enter(mock.patch.object(llm_client, "http_get_json", recorder))
        self.enter(mock.patch.multiple(
            settings, AI_ENABLED=True, AI_API_KEY="sk-test-secret-1234",
            AI_BASE_URL="https://api.example.com/v1", AI_MODEL="test-model"
        ))

        _status, plain = self.request("GET", "/api/ai/status", user_id=None)
        self.assertNotIn("probe", plain["data"])
        self.assertEqual(recorder.call_count, 0)

        status, probed = self.request("GET", "/api/ai/status?probe=1",
                                      user_id=None)
        self.assertEqual(status, 200)
        probe = probed["data"]["probe"]
        self.assertTrue(probe["reachable"])
        self.assertEqual(probe["http_status"], 200)
        self.assertEqual(sorted(probe), ["http_status", "latency_ms", "reachable"])
        self.assertEqual(
            recorder.call_args[0][0], "https://api.example.com/v1/models"
        )
        self.assertNotIn("sk-test-secret-1234", json.dumps(probed))

        for value in ("2", "-1", "abc"):
            status, payload = self.request("GET", "/api/ai/status?probe=" + value,
                                           user_id=None)
            self.assertEqual((status, payload["code"]), (422, 4001), value)

    def test_status_probe_reports_unreachable_service(self):
        import urllib.error as error_module

        self.enter(mock.patch.object(
            llm_client, "http_get_json",
            mock.Mock(side_effect=error_module.URLError("down"))
        ))
        self.enter(mock.patch.multiple(
            settings, AI_ENABLED=True, AI_API_KEY="sk-test-secret-1234",
            AI_BASE_URL="https://api.example.com/v1", AI_MODEL="test-model"
        ))
        _status, payload = self.request("GET", "/api/ai/status?probe=1",
                                        user_id=None)
        probe = payload["data"]["probe"]
        self.assertFalse(probe["reachable"])
        self.assertEqual(probe["error"], "upstream_error")


if __name__ == "__main__":
    unittest.main()
