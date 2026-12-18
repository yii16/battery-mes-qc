"""AI 简报真实模型联调测试（默认跳过，需显式开启）。

说明：
- **默认全部跳过**。只有同时满足以下条件才执行：
  1. 设置 `RUN_AI_LIVE_TESTS=1`；
  2. `backend/.env` 中已配置 AI_ENABLED、AI_BASE_URL、AI_API_KEY、AI_MODEL
     （密钥只放在本机 .env，不要写进代码或提交到仓库）；
  3. 配置了 VASTBASE_*（读取真库数据，只读）。
- 会真实调用模型服务（产生 token 消耗），结果写入隔离的测试库
  `battery_mes_unittest_<uuid>`，不写业务库的 ai_briefings；
- 断言“模型输出通过全部校验”（status=OK）。若得到 FALLBACK，会把失败原因、
  校验问题和模型原始文本（节选）一并打印，便于调整提示词或配置；
- `AI_LIVE_RUNS`（默认 1）可指定连续生成次数，用来观察通过率与耗时波动。

运行方式（Git Bash）：
    cd backend
    RUN_AI_LIVE_TESTS=1 PYTHONPATH=. python -m unittest tests.test_ai_live
    AI_LIVE_RUNS=3 RUN_AI_LIVE_TESTS=1 PYTHONPATH=. python -m unittest tests.test_ai_live
"""

import os
import time
import unittest

from app.ai import llm_client
from app.db.indexes import ensure_indexes
from app.db.mongodb import mongodb
from app.services import ai_brief_service as svc
from tests import base
from tests.test_ai_vastbase_readonly import batch_with_most_inspections

RUN = os.getenv("RUN_AI_LIVE_TESTS", "").strip() == "1"
RUNS = max(int(os.getenv("AI_LIVE_RUNS", "1") or 1), 1)

skip_unless_enabled = unittest.skipUnless(
    RUN and llm_client.readiness()[0],
    "需要设置 RUN_AI_LIVE_TESTS=1 并在 backend/.env 配好 AI_* 才执行真实模型联调"
)


def setUpModule():
    if not RUN:
        return
    ready, reason, message = llm_client.readiness()
    if not ready:
        print("\n[live] 模型未就绪（%s）：%s" % (reason, message))
        return
    base.assert_safe_database(base.TEST_DB)
    mongodb.use_database(base.TEST_DB)
    mongodb.connect()
    mongodb.client.drop_database(base.TEST_DB)
    ensure_indexes(mongodb.get_database())
    svc.reset_runtime()


def tearDownModule():
    if not RUN:
        return
    base.teardown_test_db()
    svc.reset_runtime()


@skip_unless_enabled
class LiveLlmBriefTest(unittest.TestCase):
    """用真实模型生成简报；采集读取真库（只读），落库写入隔离测试库。"""

    def setUp(self):
        svc.reset_runtime()
        self.addCleanup(svc.reset_runtime)

    def test_real_model_output_passes_validation(self):
        batch_no = batch_with_most_inspections()
        status = llm_client.describe_configuration()
        print("\n[live] 服务商=%s 地址=%s 模型=%s 范围=batch:%s 次数=%d"
              % (status["provider"], status["base_url_host"],
                 status["model"], batch_no, RUNS))

        for index in range(RUNS):
            started = time.perf_counter()
            brief = svc.QualityBriefService.generate(
                "batch", batch_no, user_id="USER-001", role_code="ADMIN",
                force_refresh=True
            )
            meta = brief["llm"]
            print("[live] #%d status=%s attempts=%s latency=%sms total=%.1fs "
                  "context_chars=%s tokens=%s"
                  % (index + 1, brief["status"], meta["attempts"],
                     meta["latency_ms"], time.perf_counter() - started,
                     meta["context_chars"], meta["usage"]))
            if brief["status"] != "OK":
                self.fail(self._diagnosis(batch_no, brief))
            self.assertEqual(brief["narrative"]["source"], "llm")
            self.assertTrue(meta["validation"]["passed"])
            self.assertTrue(brief["persisted"])
            print("[live] 摘要：%s" % brief["narrative"]["summary"])
            print("[live] 建议：%s" % [
                item["action"] for item in brief["narrative"]["actions"]
            ])

    @staticmethod
    def _diagnosis(batch_no, brief):
        """FALLBACK 时给出可操作的排查信息（不含密钥）。"""
        meta = brief["llm"]
        lines = [
            "模型输出未通过校验，已降级：%s" % (meta.get("error") or {}),
            "attempts=%s latency_ms=%s context_chars=%s" % (
                meta["attempts"], meta["latency_ms"], meta["context_chars"]),
            "validation=%s" % meta.get("validation"),
        ]
        document = mongodb.get_collection(svc.AI_BRIEF_COLLECTION).find_one(
            {"scope_key": "batch:%s" % batch_no},
            sort=[("generated_at", -1)]
        ) or {}
        raw_outputs = (document.get("llm") or {}).get("raw_output") or []
        for number, raw in enumerate(raw_outputs, start=1):
            lines.append("--- 模型原始输出 #%d（前 600 字）---\n%s"
                         % (number, raw[:600]))
        return "\n".join(lines)


if __name__ == "__main__":
    unittest.main()
