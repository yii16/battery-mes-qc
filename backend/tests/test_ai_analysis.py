"""诊断算法测试（纯函数，不访问数据库）。

覆盖：数值与统计方法、DR-01~DR-15 各诊断规则、多重比较校正、
设备明细裁剪。参考值用独立的精确公式（math.comb 求和）交叉验证。
"""

import math
import unittest
from unittest import mock

from app.ai import analysis
from app.config import settings
from tests.ai_fixtures import (
    BATCH_NO, CABINET_CODES, MODEL_ID, cabinet, channel, default_channels,
    metrics_fixture
)


def run(metrics, **overrides):
    options = analysis.AnalysisOptions(**overrides)
    return analysis.analyze(metrics, options), options


def finding(outcome, category):
    return next(
        (item for item in outcome["findings"] if item["category"] == category),
        None
    )


def categories(outcome):
    return [item["category"] for item in outcome["findings"]]


def exact_binom_sf(k, n, p):
    """独立参考：P(X >= k) 的精确求和。"""
    return sum(
        math.comb(n, j) * p ** j * (1 - p) ** (n - j)
        for j in range(k, n + 1)
    )


def daily_series(rates, qty=1000):
    return [
        {"date": "2026-11-%02d" % (index + 1), "qty": qty,
         "unqualified": int(round(qty * value / 100.0)),
         "defect_rate_pct": value}
        for index, value in enumerate(rates)
    ]


class NumericHelperTest(unittest.TestCase):
    def test_round_half_up_rounds_away_from_zero(self):
        # 银行家舍入会把 3.025 舍成 3.02，这里必须与 SQL 的 ROUND 一致得到 3.03
        self.assertEqual(analysis.round_half_up(3.025, 2), 3.03)
        self.assertEqual(analysis.round_half_up(2.675, 2), 2.68)
        self.assertEqual(analysis.round_half_up(1.005, 2), 1.01)
        self.assertIsNone(analysis.round_half_up(None, 2))
        self.assertEqual(str(analysis.round_half_up(-0.001, 2)), "0.0")

    def test_rate_pct_matches_sql_round(self):
        self.assertEqual(analysis.rate_pct(3020, 100000), 3.02)
        self.assertEqual(analysis.rate_pct(2350, 100000), 2.35)
        self.assertEqual(analysis.rate_pct(96980, 100000), 96.98)
        self.assertEqual(analysis.rate_pct(1, 3), 33.33)
        self.assertEqual(analysis.rate_pct(2, 3), 66.67)
        self.assertEqual(analysis.rate_pct(1, 100000, 3), 0.001)
        self.assertEqual(analysis.rate_pct(5, 0), 0.0)

    def test_sample_std_from_sums(self):
        # [278, 280, 282, 284]：样本标准差 = sqrt(20/3)
        self.assertAlmostEqual(
            analysis.sample_std(1124, 315864, 4), math.sqrt(20 / 3.0), places=12
        )
        # 10 万个样本、均值 280.004、标准差 4：大数相减不能丢精度
        value = analysis.sample_std(28000400, "7841823985.6", 100000)
        self.assertAlmostEqual(value, 4.0, places=9)

    def test_sample_std_needs_two_samples(self):
        self.assertIsNone(analysis.sample_std(10, 100, 1))
        self.assertIsNone(analysis.sample_std(None, 100, 5))
        # 舍入误差导致方差略小于 0 时按 0 处理
        self.assertEqual(analysis.sample_std(30, 300, 3), 0.0)

    def test_normal_sf_reference_values(self):
        self.assertEqual(analysis.normal_sf(0.0), 0.5)
        self.assertAlmostEqual(analysis.normal_sf(1.96), 0.025, places=5)
        self.assertAlmostEqual(analysis.normal_sf(3.0), 0.00135, places=6)

    def test_binom_sf_matches_exact_reference(self):
        for k, n, p in ((13, 78, 0.03), (60, 100, 0.5), (8, 78, 0.03),
                       (51, 1000, 0.03), (1, 10, 0.5)):
            self.assertAlmostEqual(
                analysis.binom_sf(k, n, p), exact_binom_sf(k, n, p),
                delta=exact_binom_sf(k, n, p) * 1e-9 + 1e-15,
                msg="binom_sf(%d, %d, %s)" % (k, n, p)
            )

    def test_binom_sf_edge_cases(self):
        self.assertEqual(analysis.binom_sf(0, 10, 0.3), 1.0)
        self.assertEqual(analysis.binom_sf(11, 10, 0.3), 0.0)
        self.assertEqual(analysis.binom_sf(3, 10, 0.0), 0.0)
        self.assertEqual(analysis.binom_sf(3, 10, 1.0), 1.0)

    def test_proportion_z(self):
        expected = (0.036 - 0.03) / math.sqrt(0.03 * 0.97 / 10000)
        self.assertAlmostEqual(analysis.proportion_z(360, 10000, 0.03), expected)
        self.assertIsNone(analysis.proportion_z(5, 0, 0.03))
        self.assertIsNone(analysis.proportion_z(5, 100, 0.0))
        self.assertIsNone(analysis.proportion_z(5, 100, 1.0))

    def test_unit_p_value_switches_method_by_expected_count(self):
        # 期望计数 >= 20：带连续性校正的正态近似
        approximate = analysis.normal_sf((51 - 0.5 - 30) / math.sqrt(29.1))
        self.assertEqual(analysis.unit_p_value(51, 1000, 0.03), approximate)
        # 期望计数很小（单通道约 100 颗、不良率 3%）：精确二项分布
        self.assertEqual(analysis.unit_p_value(13, 100, 0.03),
                         analysis.binom_sf(13, 100, 0.03))
        # 小计数场景下正态近似会明显低估尾概率，所以必须用精确值
        normal = analysis.normal_sf((13 - 0.5 - 3) / math.sqrt(2.91))
        self.assertGreater(analysis.binom_sf(13, 100, 0.03), normal * 5)

    def test_process_cpk(self):
        self.assertEqual(analysis.process_cpk(280.0, 4.0, 272.0, 290.0), 0.67)
        self.assertEqual(analysis.process_cpk(280.004, 4.003, 272.0, 290.0), 0.67)
        # 均值偏向上限时取更近的一侧
        self.assertEqual(analysis.process_cpk(289.0, 3.0, 272.0, 290.0), 0.11)

    def test_process_cpk_requires_bounds_and_variation(self):
        self.assertIsNone(analysis.process_cpk(280.0, 4.0, None, 290.0))
        self.assertIsNone(analysis.process_cpk(280.0, 0.0, 272.0, 290.0))
        self.assertIsNone(analysis.process_cpk(280.0, 4.0, 291.0, 290.0))

    def test_ols_slope(self):
        self.assertAlmostEqual(analysis.ols_slope([1, 2, 3, 4]), 1.0)
        self.assertAlmostEqual(analysis.ols_slope([3, 3, 3, 3]), 0.0)
        self.assertAlmostEqual(analysis.ols_slope([4, 3, 2, 1]), -1.0)
        self.assertIsNone(analysis.ols_slope([1]))

    def test_pearson(self):
        self.assertAlmostEqual(analysis.pearson([1, 2, 3, 4], [2, 4, 6, 8]), 1.0)
        self.assertAlmostEqual(analysis.pearson([1, 2, 3, 4], [8, 6, 4, 2]), -1.0)
        self.assertIsNone(analysis.pearson([1, 2, 3], [5, 5, 5]))
        self.assertIsNone(analysis.pearson([1, 2], [3, 4]))
        # 手算：dx=[-2,-1,0,1,2]，dy=[-1,-2,1,0,2]，Σdxdy=8，Σdx²=Σdy²=10
        self.assertAlmostEqual(
            analysis.pearson([1, 2, 3, 4, 5], [2, 1, 4, 3, 5]), 0.8
        )

    def test_fisher_z_p_value(self):
        self.assertEqual(analysis.fisher_z_p_value(1.0, 10), 0.0)
        self.assertAlmostEqual(analysis.fisher_z_p_value(0.9, 10), 0.0001, delta=2e-5)
        self.assertLess(analysis.fisher_z_p_value(0.8, 10), 0.01)
        self.assertGreater(analysis.fisher_z_p_value(0.3, 10), 0.3)
        self.assertIsNone(analysis.fisher_z_p_value(0.5, 3))
        self.assertIsNone(analysis.fisher_z_p_value(None, 10))

    def test_median(self):
        self.assertEqual(analysis.median([3, 1, 2]), 2.0)
        self.assertEqual(analysis.median([4, 1, 3, 2]), 2.5)
        self.assertIsNone(analysis.median([]))

    def test_modified_z_flags_single_outlier_among_ten_cabinets(self):
        values = [25.0] * 9 + [30.0]
        # 普通 z 分数的上限是 (n-1)/sqrt(n)，10 台机柜时到不了 3
        mean = sum(values) / 10.0
        std = math.sqrt(sum((value - mean) ** 2 for value in values) / 9.0)
        self.assertLess((30.0 - mean) / std, 3.0)
        scores = analysis.modified_z_scores(values)
        self.assertGreaterEqual(scores[9], analysis.MODIFIED_Z_THRESHOLD)
        self.assertTrue(all(score == 0 for score in scores[:9]))

    def test_modified_z_uses_mad_when_values_vary(self):
        scores = analysis.modified_z_scores(
            [25.0, 25.1, 25.2, 25.0, 25.1, 25.2, 25.0, 25.1, 30.0, 25.0]
        )
        self.assertAlmostEqual(scores[8], 33.0505, places=3)
        self.assertLess(max(abs(score) for score in scores[:8] + scores[9:]), 2.0)

    def test_modified_z_handles_degenerate_input(self):
        self.assertEqual(analysis.modified_z_scores([25.0, 25.0, 25.0]),
                         [None, None, None])
        self.assertEqual(analysis.modified_z_scores([25.0, 25.1]), [None, None])

    def test_fmt(self):
        self.assertEqual(analysis.fmt(3.02), "3.02")
        self.assertEqual(analysis.fmt(3.0), "3")
        self.assertEqual(analysis.fmt(3.10), "3.1")
        self.assertEqual(analysis.fmt(280.004, 3), "280.004")
        self.assertEqual(analysis.fmt(0.001, 3), "0.001")
        self.assertEqual(analysis.fmt(None), "—")

    def test_mask_cell_code(self):
        self.assertEqual(
            analysis.mask_cell_code("FC-BATCH-DEMO-001-000001"),
            "FC-BATCH-DEMO-001-******"
        )
        self.assertEqual(analysis.mask_cell_code("CELL1"), "****")


class OptionsTest(unittest.TestCase):
    def test_options_come_from_settings(self):
        with mock.patch.multiple(
            settings,
            AI_ANALYSIS_TARGET_DEFECT_PCT=(0.5, 2.5),
            AI_ANALYSIS_Z_THRESHOLD=2.5,
            AI_ANALYSIS_MIN_SAMPLE=50,
            AI_ANALYSIS_CORR_MIN_PAIRS=5,
            AI_ANALYSIS_TOP_N=7,
            AI_MASK_CELL_CODES=True
        ):
            options = analysis.AnalysisOptions.from_settings()
        self.assertEqual((options.target_min, options.target_max), (0.5, 2.5))
        self.assertEqual(options.z_threshold, 2.5)
        self.assertEqual(options.min_sample, 50)
        self.assertEqual(options.corr_min_pairs, 5)
        self.assertEqual(options.top_n, 7)
        self.assertTrue(options.mask_cell_codes)

    def test_as_meta_exposes_thresholds_for_number_grounding(self):
        meta = analysis.AnalysisOptions(target_min=1.0, target_max=3.0).as_meta()
        self.assertEqual(meta["target_defect_rate_pct"], [1.0, 3.0])
        for name in ("tolerance_pp", "z_threshold", "min_sample",
                     "corr_min_pairs", "top_n"):
            self.assertIn(name, meta)


class AnalysisStatusTest(unittest.TestCase):
    def test_no_data_short_circuit(self):
        outcome, _ = run(metrics_fixture(inspected=0, unqualified=0))
        self.assertEqual(outcome["status"], "NO_DATA")
        self.assertEqual(len(outcome["findings"]), 1)
        self.assertEqual(outcome["findings"][0]["id"], "F-01")
        self.assertEqual(outcome["findings"][0]["category"], "NO_DATA")
        self.assertEqual(
            [limit["code"] for limit in outcome["evidence_limits"]], ["NO_DATA"]
        )

    def test_baseline_has_only_informational_equipment_finding(self):
        outcome, _ = run(metrics_fixture())
        self.assertEqual(outcome["status"], "OK")
        self.assertNotIn("CABINET", categories(outcome))
        self.assertNotIn("CHANNEL", categories(outcome))
        normal = finding(outcome, "EQUIPMENT_NORMAL")
        self.assertEqual(normal["severity"], "info")
        self.assertEqual(normal["evidence"]["cabinets_tested"], 10)
        self.assertEqual(normal["evidence"]["channels_tested"], 100)

    def test_small_sample_is_flagged_but_still_analyzed(self):
        outcome, _ = run(metrics_fixture(inspected=20, unqualified=1))
        codes = [limit["code"] for limit in outcome["evidence_limits"]]
        self.assertIn("INSUFFICIENT_SAMPLE", codes)
        self.assertEqual(finding(outcome, "INSUFFICIENT_SAMPLE")["severity"], "info")
        self.assertIsNotNone(finding(outcome, "DEFECT_LEVEL"))

    def test_findings_are_sorted_by_severity_and_numbered(self):
        metrics = metrics_fixture(
            unqualified=450, retest_cells=3, downgraded=1,
            changes=[{"cell_code": "FC-X-1", "batch_no": BATCH_NO,
                      "first_grade": "A", "final_grade": "REJECT"}],
            data_quality={"pending_rows": 4, "inconsistent_rows": 0,
                          "models_without_qualified_rule": [],
                          "retained_retest_disposal": 0}
        )
        outcome, _ = run(metrics)
        ranks = [analysis.SEVERITY_RANK[item["severity"]]
                 for item in outcome["findings"]]
        self.assertEqual(ranks, sorted(ranks))
        self.assertEqual(
            [item["id"] for item in outcome["findings"]],
            ["F-%02d" % index for index in range(1, len(outcome["findings"]) + 1)]
        )
        for item in outcome["findings"]:
            self.assertTrue(item["metric_refs"])
            self.assertIn(item["severity"], ("high", "medium", "low", "info"))


class DefectRulesTest(unittest.TestCase):
    def test_defect_level_inside_target_band(self):
        item = finding(run(metrics_fixture(unqualified=200))[0], "DEFECT_LEVEL")
        self.assertEqual(item["severity"], "info")
        self.assertIn("区间内", item["title"])
        self.assertEqual(item["evidence"]["defect_rate_pct"], 2.0)
        self.assertEqual(item["evidence"]["target_pct"], [1.0, 3.0])

    def test_defect_level_at_upper_edge(self):
        item = finding(run(metrics_fixture(unqualified=260))[0], "DEFECT_LEVEL")
        self.assertEqual(item["severity"], "info")
        self.assertIn("上沿", item["title"])

    def test_defect_level_above_band(self):
        item = finding(run(metrics_fixture(unqualified=400))[0], "DEFECT_LEVEL")
        self.assertEqual(item["severity"], "medium")
        self.assertIn("超出目标区间", item["title"])

    def test_defect_level_critical(self):
        item = finding(run(metrics_fixture(unqualified=450))[0], "DEFECT_LEVEL")
        self.assertEqual(item["severity"], "high")

    def test_defect_level_below_band(self):
        item = finding(run(metrics_fixture(unqualified=20))[0], "DEFECT_LEVEL")
        self.assertEqual(item["severity"], "low")
        self.assertIn("低于目标区间", item["title"])

    def test_dominant_defect_type(self):
        item = finding(run(metrics_fixture())[0], "DEFECT_TYPE")
        self.assertEqual(item["severity"], "medium")
        self.assertEqual(item["title"], "容量偏低是最主要的不良类型，占不良数的 78%（234/300）")
        self.assertEqual(item["evidence"]["primary_type"], "CAPACITY_LOW")
        self.assertEqual(item["evidence"]["share_pct"], 78.0)

    def test_dispersed_defect_types(self):
        outcome, _ = run(metrics_fixture(
            defect_primary={"CAPACITY_LOW": 120, "ACIR_HIGH": 100, "K_HIGH": 80}
        ))
        item = finding(outcome, "DEFECT_TYPE")
        self.assertEqual(item["severity"], "info")
        self.assertIn("分布分散", item["title"])
        self.assertIn("容量偏低", item["title"])

    def test_no_defect_type_without_unqualified(self):
        outcome, _ = run(metrics_fixture(unqualified=0))
        self.assertIsNone(finding(outcome, "DEFECT_TYPE"))

    def test_capability_levels(self):
        cases = (
            (6.0, "high", "严重不足"),
            (4.0, "medium", "工艺能力不足"),
            (2.5, "info", "尚可"),
            (1.5, None, None),
        )
        for std, severity, text in cases:
            outcome, _ = run(metrics_fixture(capacity_std=std))
            item = finding(outcome, "CAPABILITY")
            if severity is None:
                self.assertIsNone(item, msg="std=%s" % std)
                continue
            self.assertEqual(item["severity"], severity, msg="std=%s" % std)
            self.assertIn(text, item["title"], msg="std=%s" % std)
            self.assertIn(MODEL_ID, item["title"])

    def test_capability_skipped_without_qualified_rule(self):
        outcome, _ = run(metrics_fixture(lsl=None, usl=None))
        self.assertIsNone(finding(outcome, "CAPABILITY"))

    def test_trend_rising(self):
        # 最小二乘斜率 0.1164 个百分点/天，10 天累计 1.05，超过 1.0 的判定线
        rates = [2.0, 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8, 3.2]
        outcome, _ = run(metrics_fixture(daily=daily_series(rates)))
        item = finding(outcome, "TREND")
        self.assertEqual(item["severity"], "low")
        self.assertIn("近 10 天", item["title"])
        self.assertIn("上升", item["title"])
        self.assertAlmostEqual(item["evidence"]["change_pp"], 1.05, places=2)
        self.assertEqual(item["evidence"]["days"], 10)

    def test_trend_falling(self):
        rates = [3.2, 2.8, 2.7, 2.6, 2.5, 2.4, 2.3, 2.2, 2.1, 2.0]
        outcome, _ = run(metrics_fixture(daily=daily_series(rates)))
        item = finding(outcome, "TREND")
        self.assertEqual(item["severity"], "info")
        self.assertIn("下降", item["title"])

    def test_trend_flat_has_no_finding(self):
        outcome, _ = run(metrics_fixture())
        self.assertIsNone(finding(outcome, "TREND"))

    def test_trend_needs_enough_days(self):
        outcome, _ = run(metrics_fixture(daily=daily_series([1.0, 2.0, 3.0, 4.0])))
        self.assertIsNone(finding(outcome, "TREND"))

    def test_trend_ignores_low_volume_days(self):
        rates = [1.0, 1.5, 2.0, 2.5, 3.0, 3.5]
        low_volume = daily_series(rates)
        for day in low_volume[:4]:
            day["qty"] = 10
        outcome, _ = run(metrics_fixture(daily=low_volume))
        self.assertIsNone(finding(outcome, "TREND"))

    def test_retest_findings(self):
        changes = [
            {"cell_code": "FC-BATCH-DEMO-001-000001", "batch_no": BATCH_NO,
             "first_grade": "A", "final_grade": "REJECT"},
            {"cell_code": "FC-BATCH-DEMO-001-000002", "batch_no": BATCH_NO,
             "first_grade": "B", "final_grade": "C"},
        ]
        outcome, _ = run(metrics_fixture(
            retest_cells=5, downgraded=2, changes=changes
        ))
        items = [item for item in outcome["findings"] if item["category"] == "RETEST"]
        self.assertEqual([item["severity"] for item in items], ["low", "info"])
        self.assertIn("2 颗电芯复测后由合格降为不合格", items[0]["title"])
        self.assertIn("FC-BATCH-DEMO-001-000001（A→REJECT）", items[0]["title"])
        self.assertIn("共 5 颗电芯经过复测（复测率 0.05%）", items[1]["title"])

    def test_retest_cell_codes_can_be_masked(self):
        changes = [{"cell_code": "FC-BATCH-DEMO-001-000001", "batch_no": BATCH_NO,
                    "first_grade": "A", "final_grade": "REJECT"}]
        outcome, _ = run(
            metrics_fixture(retest_cells=1, downgraded=1, changes=changes),
            mask_cell_codes=True
        )
        item = finding(outcome, "RETEST")
        self.assertIn("FC-BATCH-DEMO-001-******", item["title"])
        self.assertNotIn("000001）", item["title"])
        self.assertEqual(item["evidence"]["changes"][0]["cell_code"],
                         "FC-BATCH-DEMO-001-******")

    def test_no_retest_no_finding(self):
        self.assertIsNone(finding(run(metrics_fixture())[0], "RETEST"))

    def test_data_quality_findings(self):
        outcome, _ = run(metrics_fixture(data_quality={
            "pending_rows": 12, "inconsistent_rows": 3,
            "models_without_qualified_rule": [MODEL_ID],
            "retained_retest_disposal": 0
        }))
        items = [item for item in outcome["findings"]
                 if item["category"] == "DATA_QUALITY"]
        self.assertEqual(len(items), 3)
        self.assertTrue(all(item["severity"] == "high" for item in items))
        self.assertIn("12 条", items[0]["title"])
        self.assertIn(MODEL_ID, items[2]["title"])


class EquipmentRulesTest(unittest.TestCase):
    def test_cabinet_with_high_defect_rate_is_flagged(self):
        cabinets = [cabinet(code) for code in CABINET_CODES]
        cabinets[2] = cabinet("CABINET-03", unqualified=60)
        outcome, _ = run(metrics_fixture(unqualified=330, cabinets=cabinets))
        item = finding(outcome, "CABINET")
        self.assertEqual(item["severity"], "high")
        self.assertEqual(item["title"],
                         "机柜 CABINET-03 不良率 6% 显著偏高（60/1000，z=4.78）")
        self.assertLessEqual(item["evidence"]["p_value"], 0.00135 / 10)

    def test_cabinet_below_threshold_is_not_flagged(self):
        cabinets = [cabinet(code) for code in CABINET_CODES]
        cabinets[2] = cabinet("CABINET-03", unqualified=50)
        outcome, _ = run(metrics_fixture(unqualified=350, cabinets=cabinets))
        self.assertIsNone(finding(outcome, "CABINET"))
        self.assertIsNotNone(finding(outcome, "EQUIPMENT_NORMAL"))

    def test_units_below_minimum_sample_are_never_flagged(self):
        channels = default_channels()
        channels[0] = channel("CABINET-01", 1, tested=10, unqualified=5,
                              channel_id=1)
        cabinets = [cabinet(code) for code in CABINET_CODES]
        outcome, _ = run(metrics_fixture(cabinets=cabinets, channels=channels))
        self.assertIsNone(finding(outcome, "CHANNEL"))
        self.assertIsNone(finding(outcome, "CABINET"))

    def test_channel_cluster_in_one_cabinet(self):
        channels = default_channels()
        for index in (10, 11, 12):
            channels[index] = channel("CABINET-02", index - 9, unqualified=14,
                                      channel_id=100 + index - 9)
        outcome, _ = run(metrics_fixture(unqualified=333, channels=channels))
        item = finding(outcome, "CHANNEL")
        self.assertEqual(item["severity"], "medium")
        self.assertEqual(item["title"], "机柜 CABINET-02 有 3 个通道的不良率显著偏高")
        self.assertEqual(item["evidence"]["channels"], [1, 2, 3])

    def test_scattered_channels_are_listed(self):
        channels = default_channels()
        channels[2] = channel("CABINET-01", 3, unqualified=14, channel_id=3)
        channels[56] = channel("CABINET-06", 7, unqualified=14, channel_id=507)
        outcome, _ = run(metrics_fixture(unqualified=322, channels=channels))
        item = finding(outcome, "CHANNEL")
        self.assertEqual(item["severity"], "low")
        self.assertEqual(item["title"], "2 个通道的不良率显著偏高：CABINET-01#3、CABINET-06#7")
        self.assertEqual(item["evidence"]["channel_count"], 2)

    def test_cabinet_capacity_shift(self):
        cabinets = [cabinet(code) for code in CABINET_CODES]
        cabinets[4] = cabinet("CABINET-05", avg_capacity_ah=281.5)
        outcome, _ = run(metrics_fixture(cabinets=cabinets))
        item = finding(outcome, "CABINET")
        self.assertEqual(item["severity"], "medium")
        self.assertEqual(item["title"], "机柜 CABINET-05 平均容量偏高（281.5 Ah，z=11.83）")

    def test_cabinet_capacity_shift_needs_single_model(self):
        metrics = metrics_fixture()
        second = dict(metrics["measurement"]["models"][0], model_id="MODEL-NCM-12B")
        metrics["measurement"]["models"].append(second)
        metrics["scope"]["model_ids"].append("MODEL-NCM-12B")
        cabinets = [cabinet(code) for code in CABINET_CODES]
        cabinets[4] = cabinet("CABINET-05", avg_capacity_ah=281.5)
        metrics["equipment"]["cabinets"] = cabinets
        outcome, _ = run(metrics)
        self.assertIsNone(finding(outcome, "CABINET"))

    def test_channel_status_reports_disabled_channels(self):
        cabinets = [cabinet(code) for code in CABINET_CODES]
        cabinets[2] = cabinet("CABINET-03", active=126)
        outcome, _ = run(metrics_fixture(cabinets=cabinets))
        items = [item for item in outcome["findings"]
                 if item["category"] == "CHANNEL_STATUS"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["severity"], "low")
        self.assertEqual(
            items[0]["title"], "机柜 CABINET-03 有 2 个通道停用（可用 126/128，停用率 1.56%）"
        )
        self.assertEqual(items[0]["evidence"]["disabled_rate_pct"], 1.56)

    def test_channel_status_reports_faulty_cabinet(self):
        cabinets = [cabinet(code) for code in CABINET_CODES]
        cabinets[6] = cabinet("CABINET-07", run_status="FAULT")
        outcome, _ = run(metrics_fixture(cabinets=cabinets))
        item = finding(outcome, "CHANNEL_STATUS")
        self.assertEqual(item["severity"], "medium")
        self.assertIn("运行状态为故障（FAULT）", item["title"])

    def test_channel_status_summarizes_many_cabinets(self):
        cabinets = [cabinet(code) for code in CABINET_CODES]
        for index in range(5):
            cabinets[index] = cabinet(CABINET_CODES[index], active=126)
        outcome, _ = run(metrics_fixture(cabinets=cabinets))
        item = finding(outcome, "CHANNEL_STATUS")
        self.assertEqual(item["severity"], "low")
        self.assertEqual(item["title"], "5 台机柜共 10 个通道停用，请按检修计划处理")


class PersistenceRuleTest(unittest.TestCase):
    def two_batch_fixture(self, flagged_batches):
        batches = [
            {"batch_no": "B-A", "inspected_count": 10000},
            {"batch_no": "B-B", "inspected_count": 10000}
        ]
        cabinets = []
        for code in CABINET_CODES:
            rows = {
                name: {"tested": 1000, "unqualified": 30,
                       "avg_capacity_ah": 280.0}
                for name in ("B-A", "B-B")
            }
            for name in flagged_batches.get(code, []):
                rows[name] = {"tested": 1000, "unqualified": 60,
                              "avg_capacity_ah": 280.0}
            cabinets.append(
                cabinet(code, tested=2000, unqualified=60, by_batch=rows)
            )
        return metrics_fixture(
            inspected=20000, unqualified=600, cabinets=cabinets, batches=batches
        )

    def test_same_cabinet_flagged_in_adjacent_batches(self):
        outcome, _ = run(self.two_batch_fixture({"CABINET-04": ["B-A", "B-B"]}))
        item = finding(outcome, "BATCH_PERSISTENCE")
        self.assertEqual(item["severity"], "high")
        self.assertEqual(
            item["title"], "机柜 CABINET-04 在相邻批次 B-A、B-B 的不良率均显著偏高"
        )
        self.assertNotIn("SINGLE_BATCH",
                         [x["code"] for x in outcome["evidence_limits"]])

    def test_flagged_in_one_batch_only(self):
        outcome, _ = run(self.two_batch_fixture({"CABINET-04": ["B-A"]}))
        self.assertIsNone(finding(outcome, "BATCH_PERSISTENCE"))

    @staticmethod
    def set_capacity(metrics, code, avg_by_batch):
        """把指定机柜在各批次的平均容量改成给定值。"""
        for item in metrics["equipment"]["cabinets"]:
            if item["cabinet_code"] == code:
                for name, value in avg_by_batch.items():
                    item["by_batch"][name]["avg_capacity_ah"] = value
        return metrics

    def test_capacity_shift_in_adjacent_batches_also_counts(self):
        # 整体均值 280.004、标准差 4、每批 1000 颗：z = 0.496 / (4 / √1000) ≈ 3.92
        metrics = self.set_capacity(
            self.two_batch_fixture({}), "CABINET-04",
            {"B-A": 280.5, "B-B": 280.5}
        )
        outcome, _ = run(metrics)
        item = finding(outcome, "BATCH_PERSISTENCE")
        self.assertEqual(item["severity"], "high")
        self.assertEqual(
            item["title"],
            "机柜 CABINET-04 在相邻批次 B-A、B-B 均出现显著异常"
            "（B-A：平均容量偏移；B-B：平均容量偏移）"
        )
        self.assertEqual(
            item["evidence"]["triggers"],
            {"B-A": ["平均容量偏移"], "B-B": ["平均容量偏移"]}
        )

    def test_defect_rate_then_capacity_shift_counts_as_persistent(self):
        metrics = self.set_capacity(
            self.two_batch_fixture({"CABINET-04": ["B-A"]}),
            "CABINET-04", {"B-B": 280.5}
        )
        outcome, _ = run(metrics)
        item = finding(outcome, "BATCH_PERSISTENCE")
        self.assertEqual(item["severity"], "high")
        self.assertEqual(
            item["title"],
            "机柜 CABINET-04 在相邻批次 B-A、B-B 均出现显著异常"
            "（B-A：不良率偏高；B-B：平均容量偏移）"
        )
        self.assertEqual(item["evidence"]["batches"], ["B-A", "B-B"])

    def test_capacity_shift_below_threshold_does_not_count(self):
        # z ≈ 1.55，未达 3
        metrics = self.set_capacity(
            self.two_batch_fixture({}), "CABINET-04",
            {"B-A": 280.2, "B-B": 280.2}
        )
        outcome, _ = run(metrics)
        self.assertIsNone(finding(outcome, "BATCH_PERSISTENCE"))

    def test_capacity_shift_ignored_with_multiple_models(self):
        # 多型号时容量偏移没有统一参照，只能按不良率判断
        metrics = self.set_capacity(
            self.two_batch_fixture({}), "CABINET-04",
            {"B-A": 280.5, "B-B": 280.5}
        )
        other = dict(metrics["measurement"]["models"][0])
        other["model_id"] = "MODEL-NCM-12B"
        metrics["measurement"]["models"].append(other)
        outcome, _ = run(metrics)
        self.assertIsNone(finding(outcome, "BATCH_PERSISTENCE"))

    def test_requires_at_least_two_batches(self):
        outcome, _ = run(metrics_fixture())
        self.assertIsNone(finding(outcome, "BATCH_PERSISTENCE"))
        self.assertEqual(
            [limit["code"] for limit in outcome["evidence_limits"]],
            ["SINGLE_BATCH", "CURVE_COVERAGE_INSUFFICIENT"]
        )


class TemperatureRulesTest(unittest.TestCase):
    def sampled(self, correlation, cabinets=None):
        block = {
            "status": "sampled", "curve_binds": 400, "curve_cells": 400,
            "cells_in_scope": 10000, "coverage_pct": 4.0,
            "doc_cap_reached": False, "temp_alert_c": 39.5,
            "cabinets": cabinets if cabinets is not None else [
                {"cabinet_code": code, "curve_binds": 40, "temp_avg_c": 25.0 + index * 0.1,
                 "temp_max_c": 30.0, "over_temp_steps": 0, "hot_step": None}
                for index, code in enumerate(CABINET_CODES)
            ],
            "correlation": correlation, "channel_correlation": None,
            "limit_code": "CURVE_COVERAGE_PARTIAL", "detail": "曲线为抽样证据"
        }
        return metrics_fixture(temperature=block)

    def test_skipped_without_curves(self):
        outcome, _ = run(metrics_fixture())
        self.assertIsNone(finding(outcome, "TEMPERATURE_CORRELATION"))

    def test_significant_correlation(self):
        outcome, _ = run(self.sampled(
            {"n": 10, "coefficient": 0.8, "p_value": 0.003653, "significant": True}
        ))
        item = finding(outcome, "TEMPERATURE_CORRELATION")
        self.assertEqual(item["severity"], "medium")
        self.assertEqual(
            item["title"], "机柜平均温度与平均容量呈显著正相关（r=0.8，n=10）"
        )

    def test_negative_correlation(self):
        outcome, _ = run(self.sampled(
            {"n": 10, "coefficient": -0.8, "p_value": 0.003653, "significant": True}
        ))
        self.assertIn("显著负相关（r=-0.8，n=10）",
                      finding(outcome, "TEMPERATURE_CORRELATION")["title"])

    def test_weak_correlation_is_informational(self):
        outcome, _ = run(self.sampled(
            {"n": 10, "coefficient": 0.1, "p_value": 0.78, "significant": False}
        ))
        item = finding(outcome, "TEMPERATURE_CORRELATION")
        self.assertEqual(item["severity"], "info")
        self.assertIn("未发现机柜温度与平均容量的显著相关", item["title"])

    def test_correlation_needs_minimum_pairs(self):
        outcome, _ = run(self.sampled(
            {"n": 5, "coefficient": 0.9, "p_value": 0.04, "significant": True}
        ))
        self.assertIsNone(finding(outcome, "TEMPERATURE_CORRELATION"))

    def test_over_temperature_step(self):
        cabinets = [
            {"cabinet_code": code, "curve_binds": 40, "temp_avg_c": 25.0,
             "temp_max_c": 30.0, "over_temp_steps": 0, "hot_step": None}
            for code in CABINET_CODES
        ]
        cabinets[1].update(
            temp_max_c=40.6, over_temp_steps=2,
            hot_step={"process_type": "FORMATION", "step_no": 3,
                      "temp_max_c": 40.6, "limit_c": 40.5}
        )
        outcome, _ = run(self.sampled(None, cabinets))
        item = finding(outcome, "TEMPERATURE_CORRELATION")
        self.assertEqual(item["severity"], "medium")
        self.assertEqual(
            item["title"],
            "机柜 CABINET-02 有 2 个工步的曲线最高温度 40.6℃，超过工艺上限 40.5℃"
        )
        self.assertEqual(item["evidence"]["step"], "FORMATION-3")

    def test_hot_cabinet_outlier(self):
        cabinets = [
            {"cabinet_code": code, "curve_binds": 40,
             "temp_avg_c": 25.0 + (index % 3) * 0.1,
             "temp_max_c": 30.0, "over_temp_steps": 0, "hot_step": None}
            for index, code in enumerate(CABINET_CODES)
        ]
        cabinets[8]["temp_avg_c"] = 30.0
        outcome, _ = run(self.sampled(None, cabinets))
        items = [item for item in outcome["findings"]
                 if item["category"] == "TEMPERATURE_CORRELATION"]
        self.assertEqual(len(items), 1)
        self.assertIn("机柜 CABINET-09 平均温度 30℃ 明显高于其他机柜", items[0]["title"])
        self.assertEqual(items[0]["evidence"]["z"], 33.1)
        self.assertEqual(items[0]["evidence"]["cabinet_count"], 10)

    def test_temperature_limit_is_passed_through(self):
        outcome, _ = run(self.sampled(None))
        limit = next(
            item for item in outcome["evidence_limits"]
            if item["code"] == "CURVE_COVERAGE_PARTIAL"
        )
        self.assertEqual(limit["detail"], "曲线为抽样证据")


class TrimEquipmentTest(unittest.TestCase):
    def test_channels_are_trimmed_to_top_n_with_flagged_first(self):
        channels = default_channels()
        channels[7] = channel("CABINET-01", 8, unqualified=14, channel_id=8)
        channels[55] = channel("CABINET-06", 6, unqualified=14, channel_id=506)
        metrics = metrics_fixture(unqualified=322, channels=channels)
        options = analysis.AnalysisOptions(top_n=5)
        analysis.annotate_equipment(metrics, options)
        analysis.trim_equipment(metrics, options.top_n)

        equipment = metrics["equipment"]
        self.assertEqual(len(equipment["channels"]), 5)
        self.assertTrue(equipment["channels"][0]["flagged"])
        self.assertTrue(equipment["channels"][1]["flagged"])
        z_scores = [item["z"] for item in equipment["channels"][2:]]
        self.assertEqual(z_scores, sorted(z_scores, reverse=True))
        self.assertEqual(equipment["channel_summary"], {
            "channel_count": 100, "tested_channels": 100, "anomaly_count": 2
        })
        self.assertEqual(equipment["cabinet_count"], 10)

    def test_all_channels_kept_when_not_more_than_top_n(self):
        metrics = metrics_fixture(channels=default_channels()[:4])
        analysis.trim_equipment(metrics, 10)
        self.assertEqual(len(metrics["equipment"]["channels"]), 4)
        self.assertEqual(metrics["equipment"]["channel_summary"]["channel_count"], 4)

    def test_annotate_equipment_adds_significance_fields(self):
        metrics = metrics_fixture()
        analysis.annotate_equipment(metrics, analysis.AnalysisOptions())
        first = metrics["equipment"]["cabinets"][0]
        for name in ("defect_rate_pct", "z", "p_value", "flagged", "capacity_z"):
            self.assertIn(name, first)
        self.assertEqual(first["defect_rate_pct"], 3.0)
        self.assertFalse(first["flagged"])
        self.assertIn("flagged", next(iter(first["by_batch"].values())))


if __name__ == "__main__":
    unittest.main()
