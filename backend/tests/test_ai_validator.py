"""LLM 输出校验测试（纯函数，不访问数据库）。

覆盖：V1 可解析、V2 结构归一化、V3 引用完整性、V4 数字溯源、V5 内容安全。
"""

import json
import unittest

from app.ai import validator
from app.ai.validator import (
    LIMITS, NumberGrounding, OutputInvalid, extract_json, iter_numbers,
    normalize_narrative, validate_narrative
)
from tests.ai_fixtures import valid_llm_output
from tests.test_ai_prompt import build

FINDING_IDS = frozenset(("F-01", "F-02", "F-03"))
TITLES = {
    "F-01": "容量偏低是最主要的不良类型，占不良数的 78%（234/300）",
    "F-02": "型号 MODEL-LFP-280A 的容量工序能力指数 Cpk=0.67，工艺能力不足",
    "F-03": "不良率 3%，位于目标区间 1%~3% 的上沿",
}


class ExtractJsonTest(unittest.TestCase):
    def test_plain_object(self):
        self.assertEqual(extract_json('{"a": 1}'), {"a": 1})

    def test_fenced_output(self):
        text = '```json\n{"a": 1}\n```'
        self.assertEqual(extract_json(text), {"a": 1})

    def test_surrounding_text(self):
        text = '好的，以下是结果：\n{"a": 1}\n希望有帮助。'
        self.assertEqual(extract_json(text), {"a": 1})

    def test_nested_object_is_taken_whole(self):
        text = '前言 {"a": {"b": 2}} 后记'
        self.assertEqual(extract_json(text), {"a": {"b": 2}})

    def test_single_element_array_wrapper_is_unwrapped(self):
        # 部分模型会把对象包进单元素数组（qwen4-max 实测）
        self.assertEqual(extract_json('[{"a": 1}]'), {"a": 1})
        self.assertEqual(
            extract_json('前缀\n[{"a": {"b": 2}}]'), {"a": {"b": 2}}
        )

    def test_multi_element_array_stays_invalid(self):
        with self.assertRaises(OutputInvalid):
            extract_json('[{"a": 1}, {"b": 2}]')

    def test_invalid_inputs(self):
        for text in ("", "   ", "不是 JSON", "[1, 2, 3]", '"字符串"', "{broken}"):
            with self.assertRaises(OutputInvalid, msg=repr(text)):
                extract_json(text)


class NumberExtractionTest(unittest.TestCase):
    def tokens(self, text):
        return [item[0] for item in iter_numbers(text)]

    def test_plain_numbers(self):
        self.assertEqual(self.tokens("合格率 96.98%，共 100,000 颗"), ["96.98", "100,000"])

    def test_identifiers_dates_and_times_are_skipped(self):
        text = ("批次 BATCH-DEMO-001 在 2026-11-10 的检测完成于 20:32:25，"
                "编号 QB-20261207-3f9a1c2e")
        self.assertEqual(self.tokens(text), [])

    def test_priority_tokens_are_skipped(self):
        self.assertEqual(self.tokens("按 P1 处理，P2 跟进"), [])

    def test_enumeration_numbers_are_skipped(self):
        self.assertEqual(self.tokens("1. 第一条\n2. 第二条\n3、第三条"), [])

    def test_trivial_counts_before_measure_words_are_skipped(self):
        self.assertEqual(self.tokens("共 3 个方面、2 条建议、1 项措施、0 类问题"), [])
        self.assertEqual(self.tokens("共 4 项措施"), ["4"])

    def test_measurements_are_kept(self):
        self.assertEqual(self.tokens("不良率 3.02%，容量 280.004 Ah，z=4.78"),
                         ["3.02", "280.004", "4.78"])


class NumberGroundingTest(unittest.TestCase):
    def setUp(self):
        self.grounding = NumberGrounding({
            "defect_rate_pct": 3.02,
            "ratio": 0.9698,
            "title": "机柜 CABINET-03 有 2 个通道停用（可用 126/128）"
        })

    def test_exact_and_rounded_values(self):
        self.assertTrue(self.grounding.has(3.02, 2))
        self.assertTrue(self.grounding.has(3.0, 1))
        self.assertTrue(self.grounding.has(3.02, 4))

    def test_ratio_and_percent_are_interchangeable(self):
        self.assertTrue(self.grounding.has(96.98, 2))
        self.assertTrue(self.grounding.has(0.0302, 4))

    def test_numbers_inside_text_are_harvested(self):
        self.assertTrue(self.grounding.has(126, 0))
        self.assertTrue(self.grounding.has(128, 0))

    def test_ungrounded_numbers_are_rejected(self):
        self.assertFalse(self.grounding.has(3.5, 1))
        self.assertFalse(self.grounding.has(999, 0))

    def test_check_text_reports_each_bad_token_once(self):
        missing = self.grounding.check_text(
            "不良率 3.5%，内阻 0.9 mΩ，仍是 3.5%。合格率 96.98%。"
        )
        self.assertEqual(
            missing, [{"token": "3.5"}, {"token": "0.9"}]
        )

    def test_tolerance_follows_the_quoted_decimals(self):
        # 引用一位小数 3.0：输入 3.02 舍入后即得，允许
        self.assertTrue(self.grounding.has(3.0, 1))
        # 引用两位小数 3.01：不是输入的舍入结果，拒绝
        self.assertFalse(self.grounding.has(3.01, 2))


class NormalizeNarrativeTest(unittest.TestCase):
    def normalize(self, data):
        return normalize_narrative(data, FINDING_IDS, TITLES)

    def test_valid_output_is_kept(self):
        narrative, issues = self.normalize({
            "summary": "整体平稳。",
            "key_findings": [{"finding_ref": "F-01", "text": "容量偏低为主"}],
            "root_cause_hypotheses": [
                {"hypothesis": "化成不充分", "basis_refs": ["F-01"],
                 "confidence": "low"}],
            "actions": [{"priority": "P2", "target_role": "工艺工程师",
                         "action": "核对工艺参数", "related_ref": "F-02"}],
            "risks": ["容量偏低"],
            "data_gaps": ["仅 1 个批次"]
        })
        self.assertEqual(issues, [])
        self.assertEqual(narrative["source"], "llm")
        self.assertEqual(sorted(narrative), [
            "actions", "data_gaps", "key_findings", "risks",
            "root_cause_hypotheses", "source", "summary"
        ])
        self.assertEqual(narrative["actions"][0]["priority"], "P2")

    def test_missing_summary_is_an_issue(self):
        _, issues = self.normalize({"summary": "  "})
        self.assertTrue(any("summary" in issue for issue in issues))

    def test_dangling_and_unreadable_references(self):
        narrative, issues = self.normalize({
            "summary": "x",
            "key_findings": [{"finding_ref": "F-09", "text": "不存在"},
                             {"finding_ref": "看不懂", "text": "乱写"},
                             {"finding_ref": "F01", "text": "宽松写法"}]
        })
        self.assertTrue(any("F-09" in issue for issue in issues))
        self.assertTrue(any("不是有效的发现编号" in issue for issue in issues))
        self.assertEqual(
            [item["finding_ref"] for item in narrative["key_findings"]], ["F-01"]
        )

    def test_loose_reference_spellings_are_normalized(self):
        _, issues = self.normalize({
            "summary": "x",
            "key_findings": [{"finding_ref": "f-2", "text": "小写带横线"},
                             {"finding_ref": "F03", "text": "无横线"},
                             {"finding_ref": " 1 ", "text": "纯数字"}]
        })
        self.assertEqual(issues, [])

    def test_hypothesis_without_basis_is_dropped(self):
        narrative, issues = self.normalize({
            "summary": "x",
            "root_cause_hypotheses": [
                {"hypothesis": "没有依据的猜测", "basis_refs": []},
                {"hypothesis": "引用不存在", "basis_refs": ["F-09"]}
            ]
        })
        self.assertEqual(narrative["root_cause_hypotheses"], [])
        # 第二条同时触发“引用不存在”和“没有有效依据”两个问题
        self.assertEqual(len(issues), 3)
        self.assertTrue(all("basis_refs" in issue for issue in issues))

    def test_key_finding_text_falls_back_to_title(self):
        narrative, _ = self.normalize({
            "summary": "x",
            "key_findings": [{"finding_ref": "F-01"}, "F-02"]
        })
        self.assertEqual(narrative["key_findings"], [
            {"finding_ref": "F-01", "text": TITLES["F-01"]},
            {"finding_ref": "F-02", "text": TITLES["F-02"]}
        ])

    def test_enums_are_normalized(self):
        narrative, issues = self.normalize({
            "summary": "x",
            "root_cause_hypotheses": [
                {"hypothesis": "原因", "basis_refs": "F-01", "confidence": "中"}],
            "actions": [
                {"priority": "1", "target_role": "设备", "action": "校准采样"},
                {"priority": "高", "target_role": "车间主任", "action": "巡检"}
            ]
        })
        self.assertEqual(issues, [])
        self.assertEqual(
            narrative["root_cause_hypotheses"][0],
            {"hypothesis": "原因", "basis_refs": ["F-01"], "confidence": "medium"}
        )
        self.assertEqual(narrative["actions"][0]["priority"], "P1")
        self.assertEqual(narrative["actions"][0]["target_role"], "设备工程师")
        self.assertEqual(narrative["actions"][1]["priority"], "P2")
        self.assertEqual(narrative["actions"][1]["target_role"], "巡检员")

    def test_lengths_and_counts_are_clipped_without_issues(self):
        narrative, issues = self.normalize({
            "summary": "长" * 500,
            "key_findings": [
                {"finding_ref": "F-01", "text": "字" * 300}
                for _ in range(8)
            ],
            "risks": ["风险%d" % index for index in range(10)],
            "data_gaps": ["缺口" * 100 for _ in range(5)]
        })
        self.assertEqual(issues, [])
        self.assertEqual(len(narrative["summary"]), validator.MAX_SUMMARY_CHARS)
        self.assertEqual(len(narrative["key_findings"]), LIMITS["key_findings"])
        self.assertEqual(len(narrative["key_findings"][0]["text"]),
                         validator.MAX_ITEM_CHARS)
        self.assertEqual(len(narrative["risks"]), LIMITS["risks"])
        self.assertEqual(len(narrative["data_gaps"]), LIMITS["data_gaps"])
        self.assertEqual(len(narrative["data_gaps"][0]), validator.MAX_GAP_CHARS)


class ValidationPipelineTest(unittest.TestCase):
    def setUp(self):
        self.context, _, self.outcome = build()
        self.grounding = NumberGrounding(self.context)
        self.findings = self.outcome["findings"]
        self.ids = [item["id"] for item in self.findings]
        self.titles = {item["id"]: item["title"] for item in self.findings}

    def validate(self, text):
        return validate_narrative(
            text, finding_ids=self.ids, finding_titles=self.titles,
            grounding=self.grounding
        )

    def test_grounded_output_passes(self):
        text = valid_llm_output(self.findings, self.outcome["evidence_limits"])
        narrative, validation = self.validate(text)
        self.assertEqual(validation, {
            "passed": True, "unverified_numbers": [], "dangling_refs": []
        })
        self.assertEqual(narrative["source"], "llm")
        self.assertLessEqual(len(narrative["key_findings"]), LIMITS["key_findings"])

    def test_fenced_output_passes(self):
        text = "```json\n" + valid_llm_output(
            self.findings, self.outcome["evidence_limits"]
        ) + "\n```"
        narrative, _ = self.validate(text)
        self.assertEqual(narrative["source"], "llm")

    def test_fabricated_number_is_rejected(self):
        base = json.loads(valid_llm_output(
            self.findings, self.outcome["evidence_limits"]
        ))
        base["summary"] = "不良率 3.5%，需要关注。"
        with self.assertRaises(OutputInvalid) as caught:
            self.validate(json.dumps(base, ensure_ascii=False))
        self.assertIn("summary", str(caught.exception))
        self.assertEqual(
            caught.exception.detail["unverified_numbers"],
            [{"location": "summary", "token": "3.5"}]
        )

    def test_dangling_reference_is_rejected(self):
        base = json.loads(valid_llm_output(
            self.findings, self.outcome["evidence_limits"]
        ))
        base["actions"] = [{"action": "检查设备", "related_ref": "F-09"}]
        with self.assertRaises(OutputInvalid) as caught:
            self.validate(json.dumps(base, ensure_ascii=False))
        self.assertTrue(any("F-09" in issue for issue in caught.exception.issues))

    def test_forbidden_advice_is_rejected(self):
        base = json.loads(valid_llm_output(
            self.findings, self.outcome["evidence_limits"]
        ))
        base["actions"] = [{
            "priority": "P1", "target_role": "质检员",
            "action": "将容量偏低电芯直接放行", "related_ref": self.ids[0]
        }]
        with self.assertRaises(OutputInvalid) as caught:
            self.validate(json.dumps(base, ensure_ascii=False))
        self.assertTrue(any("越权措辞" in issue for issue in caught.exception.issues))

    def test_urls_and_code_are_rejected(self):
        for text in ("详见 http://example.com/report", "执行 select * from t",
                     "```\nprint(1)\n```"):
            base = json.loads(valid_llm_output(
                self.findings, self.outcome["evidence_limits"]
            ))
            base["risks"] = [text]
            with self.assertRaises(OutputInvalid, msg=text):
                self.validate(json.dumps(base, ensure_ascii=False))

    def test_unparseable_output_is_rejected(self):
        with self.assertRaises(OutputInvalid):
            self.validate("抱歉，我无法完成。")

    def test_no_findings_means_no_valid_output(self):
        with self.assertRaises(OutputInvalid):
            validate_narrative(
                '{"summary": "x"}', finding_ids=[], finding_titles={},
                grounding=self.grounding
            )


class SuggestionAndFallbackTest(unittest.TestCase):
    def test_actions_follow_finding_severity(self):
        from app.ai.suggest_library import actions_for_findings

        _, _, outcome = build()
        actions = actions_for_findings(outcome["findings"])
        self.assertTrue(actions)
        self.assertTrue(all(item["related_ref"] for item in actions))
        priorities = {item["priority"] for item in actions}
        self.assertLessEqual(priorities, {"P1", "P2", "P3"})

    def test_high_severity_findings_map_to_p1_actions(self):
        from app.ai.suggest_library import actions_for_findings

        findings = [{
            "id": "F-01", "category": "DATA_QUALITY", "severity": "high",
            "title": "存在 12 条 PENDING 记录", "evidence": {}
        }]
        actions = actions_for_findings(findings)
        self.assertTrue(actions)
        self.assertEqual({item["priority"] for item in actions}, {"P1"})

    def test_fallback_narrative_has_same_shape_and_rules_source(self):
        from app.ai import fallback

        context, _, outcome = build()
        narrative = fallback.build_fallback_narrative(
            scope_type="batch", batch_no="BATCH-DEMO-001",
            kpi=context["metrics"]["kpi"], findings=outcome["findings"],
            evidence_limits=outcome["evidence_limits"]
        )
        self.assertEqual(narrative["source"], "rules")
        self.assertEqual(sorted(narrative), [
            "actions", "data_gaps", "key_findings", "risks",
            "root_cause_hypotheses", "source", "summary"
        ])
        self.assertIn("10000", narrative["summary"])
        self.assertIn("批次 BATCH-DEMO-001 范围内共 10000 颗", narrative["summary"])
        self.assertTrue(all(item["finding_ref"] for item in narrative["key_findings"]))
        self.assertTrue(narrative["data_gaps"])

    def test_fallback_without_suggestions(self):
        from app.ai import fallback

        context, _, outcome = build()
        narrative = fallback.build_fallback_narrative(
            scope_type="global", batch_no=None,
            kpi=context["metrics"]["kpi"], findings=outcome["findings"],
            evidence_limits=outcome["evidence_limits"], include_suggestions=False
        )
        self.assertEqual(narrative["actions"], [])
        self.assertIn("全局范围内共 10000 颗", narrative["summary"])


if __name__ == "__main__":
    unittest.main()
