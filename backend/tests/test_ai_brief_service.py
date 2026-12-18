"""AI 简报编排服务测试（不访问 Vastbase；MongoDB 使用隔离测试库）。

采集层用合成指标替换（QualityAnalysisService.collect），LLM 用假客户端，
身份查询用假函数替换；覆盖：身份与角色、限流、缓存、LLM 成功 / 修复 /
降级 / 严格模式 / 时间预算 / 并发占满、NO_DATA、落库与历史清理、读取接口。
不关心落库的用例把 _persist 替换成空实现，避免每条用例都等待远端 MongoDB。
"""

import json
import unittest
from contextlib import contextmanager
from datetime import datetime
from unittest import mock

import psycopg2
from pymongo.errors import PyMongoError

from app.ai import analysis, llm_client
from app.config import settings
from app.core.errors import AppError, not_found
from app.db.indexes import AI_BRIEF_COLLECTION
from app.db.mongodb import mongodb
from app.services import ai_brief_service as svc
from app.services.quality_analysis_service import QualityAnalysisService
from tests import base
from tests.ai_fixtures import (
    BATCH_NO, FakeLLMClient, collected_fixture, result, valid_llm_output
)

REAL_READINESS = llm_client.readiness
REAL_PERSIST = svc.QualityBriefService._persist

# user_id -> (role_code, is_active)
USERS = {
    "USER-001": ("ADMIN", True),
    "USER-002": ("QC", True),
    "USER-003": ("LEADER", True),
    "USER-004": ("QC", False),
}
EMPTY_BATCH = "BATCH-EMPTY"
BAD_OUTPUT = ('{"summary": "不良率 3.5%，引用 F-09", '
              '"key_findings": [{"finding_ref": "F-09", "text": "x"}]}')

BRIEF_KEYS = {
    "brief_id", "schema_version", "status", "scope", "generated_at",
    "requested_by", "data_hash", "kpi", "metrics", "findings",
    "evidence_limits", "narrative", "llm", "timings_ms", "cached", "persisted"
}
TIMING_KEYS = {"collect", "analyze", "llm", "validate", "persist", "total"}


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


def expected_findings():
    """与编排服务走同一条诊断流程，得到模型输出应当引用的发现与缺口。"""
    outcome = analysis.analyze(
        collected_fixture()["metrics"], analysis.AnalysisOptions()
    )
    return outcome["findings"], outcome["evidence_limits"]


def good_output():
    findings, limits = expected_findings()
    return valid_llm_output(findings, limits)


@contextmanager
def rules_only(**extra):
    """模型未启用 / 未配置：只能生成规则版简报。"""
    values = {"AI_ENABLED": False, "AI_API_KEY": "", "AI_MODEL": ""}
    values.update(extra)
    with mock.patch.multiple(settings, **values):
        yield


@contextmanager
def llm_online(**extra):
    """模型已配置且可用：readiness 直接放行，不访问网络。"""
    values = {"AI_ENABLED": True, "AI_MAX_RETRIES": 1, "AI_MAX_REPAIRS": 1,
              "AI_TIMEOUT_SECONDS": 20.0, "AI_BRIEF_BUDGET_SECONDS": 26.0}
    values.update(extra)
    with mock.patch.object(llm_client, "readiness", lambda: (True, None, None)), \
            mock.patch.multiple(settings, **values):
        yield


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        # 本文件只写简报集合：只清空它，避免每条用例都对远端做 4 次删除
        mongodb.get_collection(AI_BRIEF_COLLECTION).delete_many({})
        svc.reset_runtime()
        self.collect_calls = []
        for patcher in (
            mock.patch.object(QualityAnalysisService, "collect", self.fake_collect),
            mock.patch.object(
                svc.QualityBriefService, "_persist", lambda document: True
            )
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(svc.reset_runtime)

    def fake_collect(self, batch_no=None):
        self.collect_calls.append(batch_no)
        if batch_no == EMPTY_BATCH:
            return collected_fixture(inspected=0, unqualified=0)
        if batch_no not in (None, BATCH_NO):
            raise not_found("批次不存在：%s" % batch_no)
        return collected_fixture()

    def generate(self, client=None, batch_no=BATCH_NO, **extra):
        return svc.QualityBriefService.generate(
            "batch" if batch_no else "global", batch_no,
            user_id="USER-001", role_code="ADMIN", client=client, **extra
        )

    @staticmethod
    def generate_and_catch(**kwargs):
        with mock.patch.object(
            svc.QualityBriefService, "_persist", lambda document: True
        ):
            try:
                svc.QualityBriefService.generate(**kwargs)
            except AppError as exc:
                return exc
        raise AssertionError("应当抛出 AppError")

    @staticmethod
    def real_persistence():
        """需要真正写库的用例：恢复被 setUp 替换的 _persist。"""
        return mock.patch.object(
            svc.QualityBriefService, "_persist", REAL_PERSIST
        )


class IdentityTest(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.query_one = mock.Mock(side_effect=self.lookup)
        patcher = mock.patch.object(svc.vastbase, "query_one", self.query_one)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def lookup(sql, params=None):
        user_id = params[0]
        if user_id in USERS:
            role_code, active = USERS[user_id]
            return {"user_id": user_id, "is_active": active,
                    "role_code": role_code}
        return None

    def test_allowed_roles(self):
        for user_id, role_code in (("USER-001", "ADMIN"), ("USER-002", "QC")):
            identity = svc.resolve_identity(user_id)
            self.assertEqual(identity, {"user_id": user_id,
                                        "role_code": role_code})
            svc.require_brief_role(identity)

    def test_leader_is_forbidden(self):
        identity = svc.resolve_identity("USER-003")
        with self.assertRaises(AppError) as caught:
            svc.require_brief_role(identity)
        self.assertEqual(caught.exception.code, 4003)
        self.assertEqual(caught.exception.http_status, 403)
        self.assertEqual(caught.exception.details, {
            "role_code": "LEADER", "allowed_roles": ["ADMIN", "QC"]
        })

    def test_allowed_roles_follow_configuration(self):
        with mock.patch.object(
            settings, "AI_BRIEF_ALLOWED_ROLES", ("ADMIN", "QC", "LEADER")
        ):
            svc.require_brief_role({"user_id": "USER-003",
                                    "role_code": "LEADER"})

    def test_inactive_or_unknown_user_is_bad_request(self):
        for user_id in ("USER-004", "USER-999"):
            with self.assertRaises(AppError) as caught:
                svc.resolve_identity(user_id)
            self.assertEqual(caught.exception.code, 4000)
            self.assertEqual(caught.exception.http_status, 400)
            self.assertIn(user_id, caught.exception.msg)

    def test_missing_or_malformed_header_never_reaches_database(self):
        for user_id in (None, "", "  ", "'; DROP TABLE sys_user", "x" * 40, "-lead"):
            with self.assertRaises(AppError) as caught:
                svc.resolve_identity(user_id)
            self.assertEqual(caught.exception.code, 4000)
            self.assertIn("X-User-Id", caught.exception.msg)
        self.assertEqual(self.query_one.call_count, 0)

    def test_database_failure_is_5031(self):
        self.query_one.side_effect = psycopg2.OperationalError("connection lost")
        with self.assertRaises(AppError) as caught:
            svc.resolve_identity("USER-001")
        self.assertEqual(caught.exception.code, 5031)
        self.assertEqual(caught.exception.http_status, 503)


class ScopeTest(ServiceTestCase):
    def test_scope_combinations(self):
        cases = (
            (("batch", BATCH_NO), ("batch", BATCH_NO)),
            (("global", None), ("global", None)),
            (("batch", None), "scope=batch 时必须提供 batch_no"),
            (("global", BATCH_NO), "scope=global 时不接受 batch_no"),
            (("daily", None), "scope 只能是 batch 或 global"),
            ((None, None), "scope 只能是 batch 或 global"),
        )
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                if isinstance(expected, tuple):
                    self.assertEqual(svc.normalize_scope(*arguments), expected)
                else:
                    with self.assertRaises(AppError) as caught:
                        svc.normalize_scope(*arguments)
                    self.assertEqual(caught.exception.code, 4000)
                    self.assertIn(expected, caught.exception.msg)

    def test_scope_key(self):
        self.assertEqual(svc.scope_key("batch", BATCH_NO), "batch:" + BATCH_NO)
        self.assertEqual(svc.scope_key("global", None), "global")


class RulesOnlyBriefTest(ServiceTestCase):
    def test_fallback_brief_contract(self):
        with rules_only():
            brief = self.generate()
        self.assertEqual(set(brief), BRIEF_KEYS)
        self.assertEqual(brief["status"], "FALLBACK")
        self.assertRegex(brief["brief_id"], r"^QB-\d{8}-[0-9a-f]{8}$")
        self.assertEqual(brief["schema_version"], 1)
        self.assertFalse(brief["cached"])
        self.assertTrue(brief["persisted"])
        self.assertEqual(brief["scope"], {
            "type": "batch", "batch_no": BATCH_NO,
            "batches": [{"batch_no": BATCH_NO, "inspected_count": 10000}],
            "model_ids": ["MODEL-LFP-280A"]
        })
        self.assertRegex(
            brief["generated_at"],
            r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$"
        )
        self.assertEqual(brief["requested_by"], "USER-001")
        self.assertRegex(brief["data_hash"], r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(sorted(brief["metrics"]), sorted(svc.METRIC_BLOCKS))
        self.assertEqual(set(brief["timings_ms"]), TIMING_KEYS)
        self.assertNotIn("hint", brief)

        self.assertEqual(brief["narrative"]["source"], "rules")
        self.assertEqual(brief["llm"]["status"], "disabled")
        self.assertEqual(brief["llm"]["error"]["reason"], "disabled")
        self.assertEqual(brief["llm"]["attempts"], 0)
        self.assertNotIn("raw_output", brief["llm"])
        self.assertNotIn("input_context", brief)
        self.assertEqual(self.collect_calls, [BATCH_NO])

    def test_not_configured_reason(self):
        with rules_only(AI_ENABLED=True):
            brief = self.generate()
        self.assertEqual(brief["status"], "FALLBACK")
        self.assertEqual(brief["llm"]["status"], "not_configured")
        self.assertEqual(brief["llm"]["error"]["reason"], "not_configured")

    def test_global_scope(self):
        with rules_only():
            brief = self.generate(batch_no=None)
        self.assertEqual(brief["scope"], {
            "type": "global", "batch_no": None,
            "batches": [{"batch_no": BATCH_NO, "inspected_count": 10000}],
            "model_ids": ["MODEL-LFP-280A"]
        })
        self.assertEqual(self.collect_calls, [None])
        self.assertIn("全局范围内共 10000 颗", brief["narrative"]["summary"])

    def test_unknown_batch_propagates_404(self):
        with rules_only():
            with self.assertRaises(AppError) as caught:
                self.generate(batch_no="BATCH-NOPE")
        self.assertEqual(caught.exception.code, 4004)
        self.assertEqual(caught.exception.http_status, 404)

    def test_no_data_short_circuit(self):
        with rules_only():
            first = self.generate(batch_no=EMPTY_BATCH)
            second = self.generate(batch_no=EMPTY_BATCH)
        for brief in (first, second):
            self.assertEqual(brief["status"], "NO_DATA")
            self.assertIsNone(brief["narrative"])
            self.assertFalse(brief["persisted"])
            self.assertFalse(brief["cached"])
            self.assertEqual(brief["llm"]["status"], "skipped")
            self.assertIsNone(brief["llm"]["error"])
            self.assertEqual(brief["kpi"]["inspected_count"], 0)
            self.assertEqual(brief["findings"][0]["id"], "F-01")
            self.assertIn("没有最终检测数据", brief["hint"])
        # NO_DATA 不写缓存：两次都重新采集
        self.assertEqual(self.collect_calls, [EMPTY_BATCH, EMPTY_BATCH])

    def test_include_suggestions_false(self):
        with rules_only():
            with_suggestions = self.generate(force_refresh=True)
            without = self.generate(force_refresh=True,
                                    include_suggestions=False)
        self.assertTrue(with_suggestions["narrative"]["actions"])
        self.assertEqual(without["narrative"]["actions"], [])
        # 指纹只覆盖数据本身，与是否要求建议无关
        self.assertEqual(without["data_hash"], with_suggestions["data_hash"])

    def test_script_call_without_identity(self):
        with rules_only():
            brief = svc.QualityBriefService.generate("global")
        self.assertEqual(brief["requested_by"], "SYSTEM")
        self.assertEqual(brief["status"], "FALLBACK")


class CacheTest(ServiceTestCase):
    def test_second_call_hits_cache(self):
        with rules_only():
            first = self.generate()
            second = self.generate()
        self.assertEqual(self.collect_calls, [BATCH_NO])
        self.assertTrue(second["cached"])
        self.assertEqual(second["brief_id"], first["brief_id"])

    def test_force_refresh_bypasses_cache(self):
        with rules_only():
            first = self.generate()
            second = self.generate(force_refresh=True)
        self.assertEqual(self.collect_calls, [BATCH_NO, BATCH_NO])
        self.assertFalse(second["cached"])
        self.assertNotEqual(second["brief_id"], first["brief_id"])

    def test_cache_is_per_scope(self):
        with rules_only():
            self.generate()
            other = self.generate(batch_no=None)
        self.assertFalse(other["cached"])
        self.assertEqual(self.collect_calls, [BATCH_NO, None])

    def test_cache_respects_ttl_setting(self):
        with rules_only(), \
                mock.patch.object(settings, "AI_BRIEF_CACHE_TTL_SECONDS", 0):
            self.generate()
            second = self.generate()
        self.assertFalse(second["cached"])
        self.assertEqual(len(self.collect_calls), 2)

    def test_expired_entry_is_regenerated(self):
        with rules_only():
            first = self.generate()
            key = svc.scope_key("batch", BATCH_NO)
            created, brief = svc._runtime.cache[key]
            svc._runtime.cache[key] = (created - 10 ** 6, brief)
            second = self.generate()
        self.assertFalse(second["cached"])
        self.assertNotEqual(second["brief_id"], first["brief_id"])

    def test_cached_brief_is_a_copy(self):
        with rules_only():
            self.generate()
            cached = self.generate()
            cached["kpi"]["defect_rate_pct"] = 99.0
            again = self.generate()
        self.assertEqual(again["kpi"]["defect_rate_pct"], 3.0)

    def test_suggestions_option_has_its_own_cache_entry(self):
        with rules_only():
            with_suggestions = self.generate()
            without = self.generate(include_suggestions=False)
            again = self.generate()
        self.assertFalse(without["cached"])
        self.assertTrue(again["cached"])
        self.assertEqual(again["brief_id"], with_suggestions["brief_id"])
        self.assertNotEqual(without["brief_id"], with_suggestions["brief_id"])

    def test_strict_mode_never_serves_a_cached_fallback(self):
        with rules_only():
            self.generate()
        with rules_only(), \
                mock.patch.object(llm_client, "readiness", REAL_READINESS):
            error = self.generate_and_catch(
                scope_type="batch", batch_no=BATCH_NO, user_id="USER-001",
                role_code="ADMIN", allow_fallback=False
            )
        self.assertEqual((error.code, error.http_status), (5032, 503))
        self.assertEqual(error.details, {"reason": "disabled"})

    def test_strict_mode_accepts_a_cached_llm_brief(self):
        client = FakeLLMClient([result(good_output())])
        with llm_online():
            first = self.generate(client)
        with llm_online(AI_ENABLED=False), \
                mock.patch.object(llm_client, "readiness", REAL_READINESS):
            second = self.generate(client, allow_fallback=False)
        self.assertEqual(first["status"], "OK")
        self.assertTrue(second["cached"])
        self.assertEqual(second["brief_id"], first["brief_id"])
        self.assertEqual(len(client.calls), 1)

    def test_cache_hits_do_not_consume_rate_limit(self):
        with rules_only(), \
                mock.patch.object(settings, "AI_BRIEF_RATE_LIMIT_PER_MINUTE", 2):
            self.generate()
            for _ in range(5):
                self.assertTrue(self.generate()["cached"])


class RateLimitTest(ServiceTestCase):
    def test_limit_is_per_user_per_minute(self):
        with rules_only(), \
                mock.patch.object(settings, "AI_BRIEF_RATE_LIMIT_PER_MINUTE", 3):
            for _ in range(3):
                self.generate(force_refresh=True)
            error = self.generate_and_catch(
                scope_type="batch", batch_no=BATCH_NO, user_id="USER-001",
                role_code="ADMIN", force_refresh=True
            )
            self.assertEqual((error.code, error.http_status), (4000, 429))
            self.assertIn("每分钟最多 3 次", error.msg)
            self.assertEqual(error.details, {"limit_per_minute": 3})
            # 其他用户不受影响
            other = svc.QualityBriefService.generate(
                scope_type="batch", batch_no=BATCH_NO, user_id="USER-002",
                role_code="QC", force_refresh=True
            )
            self.assertEqual(other["status"], "FALLBACK")

    def test_window_slides(self):
        with mock.patch.object(settings, "AI_BRIEF_RATE_LIMIT_PER_MINUTE", 2):
            svc._acquire_rate_slot("u")
            svc._acquire_rate_slot("u")
            with self.assertRaises(AppError):
                svc._acquire_rate_slot("u")
            # 把最早的一次请求挪出 60 秒窗口
            svc._runtime.requests["u"][0] -= 61.0
            svc._acquire_rate_slot("u")

    def test_limit_can_be_disabled(self):
        with mock.patch.object(settings, "AI_BRIEF_RATE_LIMIT_PER_MINUTE", 0):
            for _ in range(50):
                svc._acquire_rate_slot("u")


class LlmBriefTest(ServiceTestCase):
    def setUp(self):
        super().setUp()
        online = llm_online()
        online.__enter__()
        self.addCleanup(online.__exit__, None, None, None)

    @staticmethod
    def free_permits():
        count = 0
        while svc._runtime.semaphore.acquire(timeout=0.01 if count == 0 else 0):
            count += 1
            if count >= 16:
                break
        for _ in range(count):
            svc._runtime.semaphore.release()
        return count

    def test_successful_call(self):
        client = FakeLLMClient([result(good_output())])
        brief = self.generate(client)
        self.assertEqual(brief["status"], "OK")
        self.assertEqual(brief["narrative"]["source"], "llm")
        self.assertEqual(brief["narrative"]["summary"],
                         "范围内质量状况整体平稳，主要问题为容量偏低。")
        self.assertTrue(brief["narrative"]["actions"])

        meta = brief["llm"]
        self.assertEqual(meta["status"], "ok")
        self.assertIsNone(meta["error"])
        self.assertEqual(meta["attempts"], 1)
        self.assertEqual(meta["model"], "fake-model")
        self.assertEqual(meta["provider"], "openai_compat")
        self.assertEqual(meta["prompt_version"], "qbrief-v1")
        self.assertEqual(meta["usage"]["total_tokens"], 3500)
        self.assertEqual(meta["validation"], {
            "passed": True, "unverified_numbers": [], "dangling_refs": []
        })
        self.assertGreater(meta["context_chars"], 1000)

        # 请求组织：system + user，上下文是一个 JSON 对象
        messages = client.calls[0]["messages"]
        self.assertEqual([item["role"] for item in messages], ["system", "user"])
        context = json.loads(messages[1]["content"])
        self.assertEqual(context["meta"]["scope_type"], "batch")
        self.assertIn("只能引用 JSON 中出现的数字", messages[0]["content"])
        self.assertLessEqual(client.calls[0]["timeout"], 20.0)

    def test_repair_then_success(self):
        client = FakeLLMClient([result(BAD_OUTPUT), result(good_output())])
        brief = self.generate(client)
        self.assertEqual(brief["status"], "OK")
        self.assertEqual(client.message_counts, [2, 4])
        repair = client.calls[1]["messages"]
        self.assertEqual([item["role"] for item in repair],
                         ["system", "user", "assistant", "user"])
        self.assertEqual(repair[2]["content"], BAD_OUTPUT)
        self.assertIn("你上一次的输出未通过校验", repair[3]["content"])
        self.assertIn("F-09", repair[3]["content"])
        self.assertEqual(brief["llm"]["attempts"], 2)
        self.assertTrue(brief["llm"]["validation"]["passed"])

    def test_invalid_output_falls_back_to_rules(self):
        client = FakeLLMClient([result(BAD_OUTPUT), result(BAD_OUTPUT)])
        brief = self.generate(client)
        self.assertEqual(brief["status"], "FALLBACK")
        self.assertEqual(brief["narrative"]["source"], "rules")
        self.assertEqual(brief["llm"]["status"], "error")
        self.assertEqual(brief["llm"]["error"]["reason"], "invalid_output")
        self.assertIn("F-09", brief["llm"]["error"]["message"])
        self.assertFalse(brief["llm"]["validation"]["passed"])
        self.assertTrue(brief["llm"]["validation"]["issues"])
        # 未通过校验的文字不会出现在返回的简报里
        self.assertNotIn("3.5%", json.dumps(brief, ensure_ascii=False))

    def test_strict_mode_raises_5032(self):
        client = FakeLLMClient([result(BAD_OUTPUT), result(BAD_OUTPUT)])
        error = self.generate_and_catch(
            scope_type="batch", batch_no=BATCH_NO, user_id="USER-001",
            role_code="ADMIN", client=client, allow_fallback=False
        )
        self.assertEqual((error.code, error.http_status), (5032, 503))
        self.assertEqual(error.details, {"reason": "invalid_output"})

    def test_strict_mode_when_not_configured(self):
        client = FakeLLMClient([])
        with rules_only(AI_ENABLED=True), \
                mock.patch.object(llm_client, "readiness", REAL_READINESS):
            error = self.generate_and_catch(
                scope_type="batch", batch_no=BATCH_NO, user_id="USER-001",
                role_code="ADMIN", client=client, allow_fallback=False
            )
        self.assertEqual((error.code, error.http_status), (5032, 503))
        self.assertEqual(error.details, {"reason": "not_configured"})
        self.assertEqual(client.calls, [])

    def test_strict_mode_keeps_no_data_as_200(self):
        brief = svc.QualityBriefService.generate(
            scope_type="batch", batch_no=EMPTY_BATCH, user_id="USER-001",
            role_code="ADMIN", allow_fallback=False
        )
        self.assertEqual(brief["status"], "NO_DATA")

    def test_retryable_error_is_retried_once(self):
        timeout = llm_client.LLMError("upstream_timeout", "模型服务响应超时",
                                      retryable=True)
        client = FakeLLMClient([timeout, timeout])
        with mock.patch.object(svc.time, "sleep"):
            brief = self.generate(client)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(brief["status"], "FALLBACK")
        self.assertEqual(brief["llm"]["error"]["reason"], "upstream_timeout")
        self.assertEqual(brief["llm"]["attempts"], 2)

    def test_retry_can_recover(self):
        timeout = llm_client.LLMError("upstream_timeout", "模型服务响应超时",
                                      retryable=True)
        client = FakeLLMClient([timeout, result(good_output())])
        with mock.patch.object(svc.time, "sleep"):
            brief = self.generate(client)
        self.assertEqual(brief["status"], "OK")
        self.assertEqual(brief["llm"]["attempts"], 2)

    def test_non_retryable_error_is_not_retried(self):
        auth = llm_client.LLMError("auth_failed", "模型服务拒绝了密钥",
                                   http_status=401)
        client = FakeLLMClient([auth, result(good_output())])
        brief = self.generate(client)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(brief["llm"]["error"], {
            "reason": "auth_failed", "message": "模型服务拒绝了密钥"
        })

    def test_truncated_output_is_invalid(self):
        client = FakeLLMClient([
            result(good_output(), finish_reason="length"),
            result(good_output(), finish_reason="length")
        ])
        brief = self.generate(client)
        self.assertEqual(brief["status"], "FALLBACK")
        self.assertEqual(brief["llm"]["error"]["reason"], "invalid_output")
        self.assertIn("截断", brief["llm"]["error"]["message"])

    def test_per_call_timeout_follows_remaining_budget(self):
        with llm_online(AI_TIMEOUT_SECONDS=20.0, AI_BRIEF_BUDGET_SECONDS=4.0):
            client = FakeLLMClient([result(BAD_OUTPUT), result(good_output())])
            self.generate(client)
        self.assertLessEqual(client.calls[0]["timeout"], 4.0)
        self.assertGreater(client.calls[0]["timeout"], svc.MIN_CALL_SECONDS)
        self.assertLessEqual(client.calls[1]["timeout"],
                             client.calls[0]["timeout"])

    def test_exhausted_budget_skips_the_model(self):
        with llm_online(AI_BRIEF_BUDGET_SECONDS=1.0):
            client = FakeLLMClient([result(good_output())])
            brief = self.generate(client)
        self.assertEqual(client.calls, [])
        self.assertEqual(brief["status"], "FALLBACK")
        self.assertEqual(brief["llm"]["error"]["reason"], "upstream_timeout")
        self.assertIn("时间预算不足", brief["llm"]["error"]["message"])

    def test_busy_semaphore_degrades_to_rules(self):
        svc.reset_runtime(concurrency=1)
        self.assertTrue(svc._runtime.semaphore.acquire(timeout=0.1))
        try:
            client = FakeLLMClient([result(good_output())])
            with mock.patch.object(svc, "SEMAPHORE_WAIT_SECONDS", 0.05):
                brief = self.generate(client)
                self.assertEqual(brief["status"], "FALLBACK")
                self.assertEqual(brief["llm"]["error"]["reason"], "busy")
                self.assertEqual(client.calls, [])
                error = self.generate_and_catch(
                    scope_type="batch", batch_no=BATCH_NO, user_id="USER-001",
                    role_code="ADMIN", client=client, allow_fallback=False
                )
            self.assertEqual((error.code, error.http_status), (5032, 503))
            self.assertEqual(error.details, {"reason": "busy"})
        finally:
            svc._runtime.semaphore.release()

    def test_semaphore_is_released_after_each_call(self):
        permits = settings.AI_MAX_CONCURRENCY
        self.assertEqual(self.free_permits(), permits)
        client = FakeLLMClient([result(BAD_OUTPUT), result(BAD_OUTPUT)])
        self.generate(client)
        self.assertEqual(self.free_permits(), permits)
        self.generate(FakeLLMClient([result(good_output())]), force_refresh=True)
        self.assertEqual(self.free_permits(), permits)

    def test_model_text_without_suggestions(self):
        findings, limits = expected_findings()
        plain = json.dumps({
            "summary": "整体平稳。", "key_findings": [],
            "root_cause_hypotheses": [],
            "actions": [{"priority": "P1", "target_role": "巡检员",
                         "action": "多余的建议",
                         "related_ref": findings[0]["id"]}],
            "risks": [], "data_gaps": [limits[0]["detail"]]
        }, ensure_ascii=False)
        client = FakeLLMClient([result(plain)])
        brief = self.generate(client, include_suggestions=False)
        self.assertIn("actions 必须为空数组",
                      client.calls[0]["messages"][0]["content"])
        self.assertEqual(brief["status"], "OK")
        self.assertEqual(brief["narrative"]["actions"], [])

    def test_default_client_is_created_from_configuration(self):
        created = FakeLLMClient([result(good_output())])
        with mock.patch.object(llm_client, "create_client", lambda: created):
            brief = self.generate()
        self.assertEqual(brief["status"], "OK")
        self.assertEqual(len(created.calls), 1)

    def test_unexpected_client_exception_degrades_instead_of_500(self):
        client = FakeLLMClient([TypeError("boom")])
        brief = self.generate(client)
        self.assertEqual(brief["status"], "FALLBACK")
        self.assertEqual(brief["llm"]["error"]["reason"], "upstream_error")
        self.assertIn("TypeError", brief["llm"]["error"]["message"])
        self.assertEqual(self.free_permits(), settings.AI_MAX_CONCURRENCY)

    def test_unexpected_validator_error_counts_as_invalid_output(self):
        client = FakeLLMClient([result(BAD_OUTPUT), result(BAD_OUTPUT)])
        with mock.patch.object(
            svc.validator, "validate_narrative", side_effect=KeyError("weird")
        ), self.assertLogs(svc.logger, level="ERROR"):
            brief = self.generate(client)
        self.assertEqual(brief["status"], "FALLBACK")
        self.assertEqual(brief["llm"]["error"]["reason"], "invalid_output")
        self.assertEqual(len(client.calls), 2)
        self.assertIn("输出结构无法解析", client.calls[1]["messages"][-1]["content"])


class PersistenceTest(ServiceTestCase):
    def test_brief_is_stored_with_context_and_raw_output(self):
        raw = good_output()
        with llm_online(), self.real_persistence():
            brief = self.generate(FakeLLMClient([result(raw)]))
        self.assertTrue(brief["persisted"])
        self.assertEqual(brief["timings_ms"]["persist"] > 0, True)

        document = mongodb.get_collection(AI_BRIEF_COLLECTION).find_one(
            {"brief_id": brief["brief_id"]}
        )
        self.assertEqual(document["schema_version"], 1)
        self.assertEqual(document["scope_key"], "batch:" + BATCH_NO)
        self.assertEqual(document["role_code"], "ADMIN")
        self.assertEqual(document["requested_by"], "USER-001")
        self.assertEqual(document["llm"]["raw_output"], [raw])
        self.assertEqual(document["input_context"]["meta"]["scope_type"], "batch")
        self.assertEqual(document["timings_detail"]["queries"],
                         {"model_stats": 900, "channel_quality": 1000})
        self.assertIsInstance(document["generated_at"], datetime)
        self.assertNotIn("cached", document)
        self.assertNotIn("persisted", document)

    def test_read_interfaces_hide_storage_only_fields(self):
        with rules_only(), self.real_persistence():
            brief = self.generate()
        latest = svc.QualityBriefService.latest("batch", BATCH_NO)
        self.assertEqual(latest["brief_id"], brief["brief_id"])
        self.assertEqual(set(latest), BRIEF_KEYS)
        self.assertFalse(latest["cached"])
        self.assertTrue(latest["persisted"])
        single = svc.QualityBriefService.get_brief(brief["brief_id"])
        self.assertEqual(set(single), BRIEF_KEYS)
        self.assertEqual(single["narrative"], brief["narrative"])

    def test_latest_requires_history(self):
        with self.assertRaises(AppError) as caught:
            svc.QualityBriefService.latest("batch", BATCH_NO)
        self.assertEqual((caught.exception.code, caught.exception.http_status),
                         (4004, 404))
        self.assertIn("尚未生成", caught.exception.msg)

    def test_get_brief_rejects_unknown_ids(self):
        for brief_id in ("QB-20261207-00000000", "QB-20261207-zzzzzzzz", "",
                         "'; DROP TABLE x"):
            with self.assertRaises(AppError) as caught:
                svc.QualityBriefService.get_brief(brief_id)
            self.assertEqual(caught.exception.code, 4004, brief_id)

    def test_list_is_newest_first_with_summary_fields(self):
        with rules_only(), self.real_persistence():
            first = self.generate()
            second = self.generate(force_refresh=True)
            other = self.generate(batch_no=None)

        page = svc.QualityBriefService.list_briefs(1, 10)
        self.assertEqual((page["total"], page["pages"], page["page"]), (3, 1, 1))
        self.assertEqual(
            [item["brief_id"] for item in page["items"]],
            [other["brief_id"], second["brief_id"], first["brief_id"]]
        )
        item = page["items"][0]
        self.assertEqual(set(item), {
            "brief_id", "scope", "status", "generated_at", "requested_by",
            "llm", "summary"
        })
        self.assertEqual(item["llm"], {"status": "disabled", "model": None})
        self.assertTrue(item["summary"])

        only_batch = svc.QualityBriefService.list_briefs(1, 10, BATCH_NO)
        self.assertEqual(only_batch["total"], 2)
        second_page = svc.QualityBriefService.list_briefs(2, 1, BATCH_NO)
        self.assertEqual(second_page["pages"], 2)
        self.assertEqual(second_page["items"], [only_batch["items"][1]])

    def test_history_is_capped_per_scope(self):
        with rules_only(), self.real_persistence(), \
                mock.patch.object(settings, "AI_BRIEF_HISTORY_LIMIT", 3):
            ids = [self.generate(force_refresh=True)["brief_id"]
                   for _ in range(5)]
            self.generate(batch_no=None)
        collection = mongodb.get_collection(AI_BRIEF_COLLECTION)
        self.assertEqual(
            collection.count_documents({"scope_key": "batch:" + BATCH_NO}), 3
        )
        self.assertEqual(collection.count_documents({"scope_key": "global"}), 1)
        self.assertEqual(
            svc.QualityBriefService.latest("batch", BATCH_NO)["brief_id"], ids[-1]
        )
        self.assertIsNone(collection.find_one({"brief_id": ids[0]}))

    def test_persist_failure_does_not_break_the_brief(self):
        def broken_collection():
            raise PyMongoError("disk full")

        with rules_only(), \
                mock.patch.object(svc.QualityBriefService, "_collection",
                                  broken_collection), self.real_persistence():
            brief = self.generate()
        self.assertEqual(brief["status"], "FALLBACK")
        self.assertFalse(brief["persisted"])
        self.assertFalse(brief["cached"])

    def test_analyze_only_returns_the_model_input_without_persisting(self):
        outcome = svc.QualityBriefService.analyze_only("batch", BATCH_NO)
        self.assertEqual(sorted(outcome), [
            "context", "context_chars", "data_hash", "evidence_limits",
            "findings", "generated_at", "kpi", "metrics", "scope",
            "status", "timings_ms", "trim_steps"
        ])
        self.assertEqual(outcome["status"], "OK")
        self.assertEqual(outcome["scope"]["type"], "batch")
        self.assertEqual(
            len(outcome["context"]["findings"]), len(outcome["findings"])
        )
        compact = json.dumps(outcome["context"], ensure_ascii=False,
                             sort_keys=True, separators=(",", ":"))
        self.assertEqual(outcome["context_chars"], len(compact))
        self.assertEqual(
            mongodb.get_collection(AI_BRIEF_COLLECTION).count_documents({}), 0
        )

    def test_analyze_only_propagates_unknown_batch(self):
        with self.assertRaises(AppError) as caught:
            svc.QualityBriefService.analyze_only("batch", "BATCH-NOPE")
        self.assertEqual(caught.exception.code, 4004)


if __name__ == "__main__":
    unittest.main()
