"""AI 简报采集层真库只读测试（A 负责）。

说明：
- **默认全部跳过**；显式设置 `RUN_VASTBASE_READONLY_TESTS=1` 且配置了
  `VASTBASE_*` 才执行；
- 与 `test_vastbase_api.py`（`RUN_VASTBASE_TESTS=1`，会写共享真库）不同，
  本文件对 Vastbase **只执行 SELECT**，运行期间还会把连接层的写入口
  （execute / transaction）替换成直接报错，作为防误写的保险；
- 简报落库写入的是隔离的测试库 `battery_mes_unittest_<uuid>`，不触碰业务库；
- 用途：验证采集 SQL 在云库（PG 9.2.4 兼容语法）上可执行、
  口径与现有看板接口逐项一致、耗时在预算内；
- 本文件不调用模型：无论本机是否配置了模型，都固定走规则版。

运行方式（Git Bash）：
    cd backend
    RUN_VASTBASE_READONLY_TESTS=1 PYTHONPATH=. python -m unittest tests.test_ai_vastbase_readonly
"""

import copy
import os
import re
import time
import unittest
from contextlib import contextmanager
from unittest import mock

from app.ai import analysis, llm_client, prompts, validator
from app.config import settings
from app.core.errors import AppError
from app.db.indexes import ensure_indexes
from app.db.mongodb import mongodb
from app.db.vastbase import vastbase
from app.services import ai_brief_service as svc
from app.services import quality_analysis_service as collector
from app.services.dashboard_service import DashboardService
from tests import base

RUN = os.getenv("RUN_VASTBASE_READONLY_TESTS", "").strip() == "1"

# 默认跳过；必须显式开启才访问真库
skip_unless_enabled = unittest.skipUnless(
    RUN and vastbase.is_configured(),
    "需要设置 RUN_VASTBASE_READONLY_TESTS=1 且配置 VASTBASE_* 才执行真库只读测试"
)

WRITE_KEYWORDS = re.compile(
    r"\b(insert|update|delete|merge|drop|truncate|alter|create|grant|revoke|"
    r"call|do|copy|vacuum)\b",
    re.IGNORECASE
)
PARITY_FIELDS = (
    "inspected_count", "qualified_count", "unqualified_count",
    "qualified_rate_pct", "defect_rate_pct", "grade_distribution"
)
TEMPERATURE_STATUSES = (
    "disabled", "no_curves", "insufficient_coverage", "sampled", "ok",
    "unavailable"
)
TEMPERATURE_LIMIT_CODES = (
    None, "CURVE_EVIDENCE_DISABLED", "CURVE_EVIDENCE_UNAVAILABLE",
    "CURVE_COVERAGE_INSUFFICIENT", "CURVE_COVERAGE_PARTIAL"
)


def _enabled():
    return RUN and vastbase.is_configured()


def setUpModule():
    if not _enabled():
        return
    # 只把 MongoDB 切到隔离测试库；Vastbase 保持真实连接（只读使用），
    # 因此不调用 base.setup_test_db()——它会把 Vastbase 视为未配置
    base.assert_safe_database(base.TEST_DB)
    mongodb.use_database(base.TEST_DB)
    mongodb.connect()
    mongodb.client.drop_database(base.TEST_DB)
    ensure_indexes(mongodb.get_database())
    svc.reset_runtime()


def tearDownModule():
    if not _enabled():
        return
    base.teardown_test_db()
    svc.reset_runtime()


@contextmanager
def forbid_writes():
    """把连接层的写入口替换成直接报错。"""

    def refuse(*args, **kwargs):
        raise AssertionError("只读测试不允许写 Vastbase")

    with mock.patch.object(vastbase, "execute", refuse), \
            mock.patch.object(vastbase, "transaction", refuse):
        yield


def batch_with_most_inspections():
    row = vastbase.query_one(
        """SELECT c.batch_no, COUNT(*) AS cnt
           FROM qms_inspection_result i
           JOIN mes_cell_instance c ON c.cell_code = i.cell_code
           WHERE i.is_final = TRUE
           GROUP BY c.batch_no
           ORDER BY cnt DESC, c.batch_no
           LIMIT 1"""
    )
    if row is None:
        raise unittest.SkipTest("真库没有最终检测数据，无法验证采集口径")
    return str(row["batch_no"])


def batch_without_inspections():
    row = vastbase.query_one(
        """SELECT b.batch_no
           FROM mes_production_batch b
           WHERE NOT EXISTS (
               SELECT 1 FROM mes_cell_instance c
               JOIN qms_inspection_result i
                 ON i.cell_code = c.cell_code AND i.is_final = TRUE
               WHERE c.batch_no = b.batch_no)
           ORDER BY b.batch_no
           LIMIT 1"""
    )
    return str(row["batch_no"]) if row else None


@skip_unless_enabled
class CollectorReadOnlyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with forbid_writes():
            cls.data_batch = batch_with_most_inspections()
            cls.empty_batch = batch_without_inspections()
            started = time.perf_counter()
            cls.collected_batch = collector.QualityAnalysisService.collect(
                cls.data_batch
            )
            cls.collected_global = collector.QualityAnalysisService.collect(None)
            cls.wall_seconds = time.perf_counter() - started

    def setUp(self):
        guard = forbid_writes()
        guard.__enter__()
        self.addCleanup(guard.__exit__, None, None, None)

    # ------------------------------------------------------------------
    # SQL 静态检查
    # ------------------------------------------------------------------
    def test_sql_constants_are_select_only(self):
        names = [
            name for name in dir(collector)
            if name.startswith("_SQL_") or name.startswith("_LATEST_")
        ]
        self.assertIn("_SQL_MODEL_STATS", names)
        self.assertGreaterEqual(len(names), 14)
        for name in names:
            sql = re.sub(r"%s", "?", str(getattr(collector, name)))
            self.assertRegex(sql.lstrip(), r"^(SELECT|WITH)\b", name)
            self.assertIsNone(WRITE_KEYWORDS.search(sql), "%s 含写操作" % name)

    # ------------------------------------------------------------------
    # 口径一致性
    # ------------------------------------------------------------------
    def test_batch_kpi_matches_dashboard_summary(self):
        self._assert_parity(self.collected_batch, self.data_batch)

    def test_global_kpi_matches_dashboard_summary(self):
        self._assert_parity(self.collected_global, None)

    def _assert_parity(self, collected, batch_no):
        collected = copy.deepcopy(collected)
        summary = DashboardService.summary(batch_no)
        kpi = collected["metrics"]["kpi"]
        for field in PARITY_FIELDS:
            self.assertEqual(kpi[field], summary[field],
                             "%s %s" % (batch_no or "global", field))
        self.assertEqual(sum(kpi["grade_distribution"].values()),
                         kpi["unqualified_count"] + kpi["qualified_count"])

    def test_internal_totals_are_consistent(self):
        metrics = self.collected_batch["metrics"]
        kpi = metrics["kpi"]
        inspected = kpi["inspected_count"]
        self.assertGreater(inspected, 0)
        self.assertEqual(sum(kpi["disposal"].values()), inspected)
        self.assertGreater(kpi["disposal"]["PASS"], 0)

        types = metrics["defect_types"]
        self.assertEqual(types["unqualified_total"], kpi["unqualified_count"])
        self.assertEqual(sum(types["primary"].values()),
                         kpi["unqualified_count"])
        by_grade = types["by_grade"]
        self.assertEqual(sum(by_grade.get("C", {}).values()),
                         kpi["grade_distribution"]["C"])
        self.assertEqual(sum(by_grade.get("REJECT", {}).values()),
                         kpi["grade_distribution"]["REJECT"])
        self.assertEqual(
            sum(item["inspected_count"]
                for item in metrics["measurement"]["models"]),
            inspected
        )

    def test_measurement_matches_direct_aggregate(self):
        rows = vastbase.query_all(
            """SELECT o.model_id, COUNT(*) AS inspected_count,
                      ROUND(AVG(i.actual_capacity), 3) AS cap,
                      ROUND(AVG(i.acir_value), 4) AS acir,
                      ROUND(AVG(i.calculated_k_val), 5) AS k
               FROM mes_cell_instance c
               JOIN mes_production_order o ON o.order_id = c.order_id
               JOIN qms_inspection_result i
                 ON i.cell_code = c.cell_code AND i.is_final = TRUE
               GROUP BY o.model_id"""
        )
        models = {
            item["model_id"]: item
            for item in self.collected_global["metrics"]["measurement"]["models"]
        }
        self.assertEqual(set(models), {str(row["model_id"]) for row in rows})
        for row in rows:
            model = models[str(row["model_id"])]
            self.assertEqual(model["inspected_count"], int(row["inspected_count"]))
            self.assertEqual(model["capacity_ah"]["avg"], float(row["cap"]))
            self.assertEqual(model["acir_mohm"]["avg"], float(row["acir"]))
            self.assertEqual(model["k_mv_h"]["avg"], float(row["k"]))

    def test_equipment_totals(self):
        metrics = self.collected_global["metrics"]
        inspected = metrics["kpi"]["inspected_count"]
        cabinets = metrics["equipment"]["cabinets"]
        channels = metrics["equipment"]["channels"]

        cabinet_count = vastbase.query_one(
            "SELECT COUNT(*) AS n FROM equ_formation_cabinet"
        )["n"]
        self.assertEqual(len(cabinets), int(cabinet_count))
        # 有分容绑定记录的电芯才会归到通道，所以总数不超过最终检测数
        cabinet_tested = sum(item["tested"] for item in cabinets)
        self.assertGreater(cabinet_tested, 0)
        self.assertLessEqual(cabinet_tested, inspected)
        self.assertEqual(sum(item["tested"] for item in channels), cabinet_tested)
        self.assertEqual(
            sum(item["unqualified"] for item in channels),
            sum(item["unqualified"] for item in cabinets)
        )
        self.assertEqual(
            sum(item["unqualified"] for item in cabinets),
            sum(row["unqualified"]
                for item in cabinets for row in item["by_batch"].values())
        )

        # 有效通道数与现有视图同口径
        view = {
            str(row["cabinet_code"]): int(row["active_channels"])
            for row in vastbase.query_all(
                "SELECT cabinet_code, active_channels FROM v_cabinet_utilization"
            )
        }
        for item in cabinets:
            self.assertEqual(item["active_channels"], view[item["cabinet_code"]])
            total = item["total_channels"]
            self.assertAlmostEqual(
                item["disabled_rate_pct"],
                round(100.0 * (total - item["active_channels"]) / total, 2),
                places=2
            )

    def test_retest_count_matches_direct_query(self):
        expected = int(vastbase.query_one(
            """SELECT COUNT(*) AS n FROM (
                   SELECT cell_code FROM qms_inspection_result
                   GROUP BY cell_code HAVING COUNT(*) > 1) x"""
        )["n"])
        self.assertEqual(
            self.collected_global["metrics"]["retest"]["retest_cells"], expected
        )

    def test_rules_and_bounds_come_from_effective_rules(self):
        rules = self.collected_batch["rules"]
        bounds = self.collected_batch["qualified_bounds"]
        self.assertTrue(any(item["grade"] in ("A", "B") for item in rules))
        for bound in bounds:
            matching = [
                item for item in rules
                if item["model_id"] == bound["model_id"]
                and item["grade"] in ("A", "B")
            ]
            self.assertTrue(matching, bound["model_id"])
            self.assertEqual(bound["cap_min_ah"],
                             min(item["cap_min_ah"] for item in matching))
            self.assertEqual(bound["cap_max_ah"],
                             max(item["cap_max_ah"] for item in matching))

    # ------------------------------------------------------------------
    # 边界与异常
    # ------------------------------------------------------------------
    def test_unknown_batch_raises_404(self):
        with self.assertRaises(AppError) as caught:
            collector.QualityAnalysisService.collect("BATCH-AI-NOT-EXIST")
        self.assertEqual(caught.exception.code, 4004)
        self.assertEqual(caught.exception.http_status, 404)

    def test_batch_without_inspections_short_circuits(self):
        if self.empty_batch is None:
            self.skipTest("真库里没有“无最终检测数据”的批次")
        collected = collector.QualityAnalysisService.collect(self.empty_batch)
        self.assertEqual(collected["metrics"]["kpi"]["inspected_count"], 0)
        self.assertEqual(len(collected["timings_ms"]), 2)
        outcome = analysis.analyze(
            collected["metrics"], analysis.AnalysisOptions.from_settings()
        )
        self.assertEqual(outcome["status"], "NO_DATA")

    def test_temperature_evidence_status_is_one_of_expected(self):
        for collected in (self.collected_batch, self.collected_global):
            block = collected["metrics"]["temperature_evidence"]
            self.assertIn(block["status"], TEMPERATURE_STATUSES)
            self.assertIn(block["limit_code"], TEMPERATURE_LIMIT_CODES)
            self.assertLessEqual(block["curve_cells"], block["cells_in_scope"])
            self.assertLessEqual(block["coverage_pct"], 100.0)

    # ------------------------------------------------------------------
    # 诊断与上下文
    # ------------------------------------------------------------------
    def test_analysis_and_context_on_real_data(self):
        # 诊断会原地补全并裁剪 metrics，必须在副本上进行，避免影响其他用例
        for scope_type, batch_no, collected in (
            ("batch", self.data_batch, copy.deepcopy(self.collected_batch)),
            ("global", None, copy.deepcopy(self.collected_global))
        ):
            metrics = collected["metrics"]
            options = analysis.AnalysisOptions.from_settings()
            outcome = analysis.analyze(metrics, options)
            self.assertEqual(outcome["status"], "OK")
            self.assertTrue(outcome["findings"])
            self.assertEqual(
                [item["id"] for item in outcome["findings"]],
                ["F-%02d" % (index + 1)
                 for index in range(len(outcome["findings"]))]
            )
            analysis.trim_equipment(metrics, options.top_n)
            context, _applied = prompts.build_context(
                scope_type=scope_type, batch_no=batch_no, metrics=metrics,
                findings=outcome["findings"],
                evidence_limits=outcome["evidence_limits"],
                rules_in_effect=collected["rules"],
                qualified_bounds=collected["qualified_bounds"],
                thresholds=options.as_meta(), include_suggestions=True,
                max_chars=settings.AI_CONTEXT_MAX_CHARS
            )
            size = len(prompts.canonical_json(context))
            self.assertLessEqual(size, settings.AI_CONTEXT_MAX_CHARS)
            # 标题与缺口说明里的每个数字都必须能在上下文里找到，
            # 否则模型照抄标题也会被判为编造
            grounding = validator.NumberGrounding(context)
            for item in outcome["findings"]:
                self.assertEqual(grounding.check_text(item["title"]), [],
                                 item["title"])
            for limit in outcome["evidence_limits"]:
                self.assertEqual(grounding.check_text(limit["detail"]), [])

    def test_collect_time_is_within_budget(self):
        # 设计目标 3 秒以内；这里只设防退化的上限（云端网络往返波动较大）
        print("\n[readonly] 批次 + 全局两次采集合计 %.1f 秒；分项（全局）：%s"
              % (self.wall_seconds, self.collected_global["timings_ms"]))
        self.assertLess(self.wall_seconds, 30.0)
        for label, milliseconds in self.collected_global["timings_ms"].items():
            self.assertLess(milliseconds, settings.VASTBASE_STATEMENT_TIMEOUT_MS,
                            label)


@skip_unless_enabled
class BriefReadOnlyTest(unittest.TestCase):
    """规则版简报在真库数据上的完整链路；落库写入隔离测试库。"""

    def setUp(self):
        guard = forbid_writes()
        guard.__enter__()
        self.addCleanup(guard.__exit__, None, None, None)
        svc.reset_runtime()
        self.addCleanup(svc.reset_runtime)
        # 无论本机是否配置了模型，这里都不发起真实调用
        patcher = mock.patch.object(
            llm_client, "readiness",
            lambda: (False, "disabled", "只读测试不调用模型")
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_rules_only_brief_roundtrip(self):
        batch_no = batch_with_most_inspections()
        brief = svc.QualityBriefService.generate(
            "batch", batch_no, user_id="USER-001", role_code="ADMIN"
        )
        self.assertEqual(brief["status"], "FALLBACK")
        self.assertEqual(brief["narrative"]["source"], "rules")
        self.assertTrue(brief["persisted"])
        self.assertEqual(brief["llm"]["error"]["reason"], "disabled")
        self.assertIn(batch_no, brief["narrative"]["summary"])
        self.assertTrue(brief["findings"])

        latest = svc.QualityBriefService.latest("batch", batch_no)
        self.assertEqual(latest["brief_id"], brief["brief_id"])
        page = svc.QualityBriefService.list_briefs(1, 5, batch_no)
        self.assertGreaterEqual(page["total"], 1)
        self.assertEqual(page["items"][0]["brief_id"], brief["brief_id"])

        outcome = svc.QualityBriefService.analyze_only("batch", batch_no)
        self.assertEqual(outcome["status"], "OK")
        self.assertEqual(outcome["data_hash"], brief["data_hash"])


if __name__ == "__main__":
    unittest.main()
