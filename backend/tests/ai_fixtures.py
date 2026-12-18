"""AI 质量简报测试夹具（不访问数据库）。

提供一套与 QualityAnalysisService.collect() 输出结构一致的合成指标，
以及必然能通过校验的“模型输出”和假 LLM 客户端，
供 analysis / prompt / validator / service / api 测试共用。

默认数据：10000 颗最终检测、不良 300（3.0%）、10 台机柜 × 1000 颗、
100 个通道 × 100 颗，各单元不良率都在 3% 附近，属于“无显著异常”的随机基线。
"""

import json
from typing import Any, Dict, List, Optional

from app.ai import analysis, llm_client

MODEL_ID = "MODEL-LFP-280A"
BATCH_NO = "BATCH-DEMO-001"

CABINET_CODES = ["CABINET-%02d" % index for index in range(1, 11)]

RULES = [
    {"rule_id": "RULE-LFP-A", "model_id": MODEL_ID, "grade": "A",
     "cap_min_ah": 278.0, "cap_max_ah": 286.0, "max_acir_mohm": 0.185,
     "max_k_mv_h": 0.2, "priority": 10},
    {"rule_id": "RULE-LFP-B", "model_id": MODEL_ID, "grade": "B",
     "cap_min_ah": 272.0, "cap_max_ah": 290.0, "max_acir_mohm": 0.23,
     "max_k_mv_h": 0.35, "priority": 20}
]
QUALIFIED_BOUNDS = [
    {"model_id": MODEL_ID, "cap_min_ah": 272.0, "cap_max_ah": 290.0,
     "max_acir_mohm": 0.23, "max_k_mv_h": 0.35}
]

NO_CURVES = {
    "status": "no_curves", "curve_binds": 0, "curve_cells": 0,
    "cells_in_scope": 10000, "coverage_pct": 0.0, "doc_cap_reached": False,
    "temp_alert_c": None, "cabinets": [], "correlation": None,
    "channel_correlation": None, "limit_code": "CURVE_COVERAGE_INSUFFICIENT",
    "detail": "范围内没有已登记可用的化成/分容曲线，无法评估温度与容量的相关性"
}


def rate(tested: int, unqualified: int) -> float:
    return round(100.0 * unqualified / tested, 2) if tested else 0.0


def cabinet(
    code: str, tested: int = 1000, unqualified: int = 30,
    active: int = 128, total: int = 128, **extra: Any
) -> Dict[str, Any]:
    item = {
        "cabinet_code": code, "cabinet_type": "INTEGRATED",
        "run_status": "IDLE", "total_channels": total,
        "active_channels": active,
        "disabled_rate_pct": rate(total, total - active) if total else 0.0,
        "tested": tested, "unqualified": unqualified,
        "avg_capacity_ah": 280.0, "avg_acir_mohm": 0.15,
        "by_batch": {
            BATCH_NO: {"tested": tested, "unqualified": unqualified,
                       "avg_capacity_ah": 280.0}
        }
    }
    item.update(extra)
    return item


def channel(
    code: str, index: int, tested: int = 100, unqualified: int = 3,
    **extra: Any
) -> Dict[str, Any]:
    item = {
        "channel_id": index, "channel_index": index,
        "channel_status": "NORMAL", "cabinet_code": code,
        "tested": tested, "unqualified": unqualified,
        "avg_capacity_ah": 280.0,
        "batches": {
            BATCH_NO: {"tested": tested, "unqualified": unqualified,
                       "avg_capacity_ah": 280.0}
        }
    }
    item.update(extra)
    return item


def default_channels() -> List[Dict[str, Any]]:
    # 10 台机柜 × 10 个通道；channel_id 全局唯一，channel_index 在机柜内从 1 开始
    channels = []
    for position, code in enumerate(CABINET_CODES):
        for index in range(1, 11):
            channels.append(
                channel(code, index, channel_id=position * 100 + index)
            )
    return channels


def metrics_fixture(
    *,
    inspected: int = 10000,
    unqualified: int = 300,
    reject: Optional[int] = None,
    capacity_avg: float = 280.004,
    capacity_std: float = 4.0,
    lsl: Optional[float] = 272.0,
    usl: Optional[float] = 290.0,
    cabinets: Optional[List[Dict[str, Any]]] = None,
    channels: Optional[List[Dict[str, Any]]] = None,
    batches: Optional[List[Any]] = None,
    defect_primary: Optional[Dict[str, int]] = None,
    daily: Optional[List[Dict[str, Any]]] = None,
    retest_cells: int = 0,
    downgraded: int = 0,
    changes: Optional[List[Dict[str, Any]]] = None,
    temperature: Optional[Dict[str, Any]] = None,
    data_quality: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """合成一份与采集服务输出结构相同的 metrics。"""
    reject = int(unqualified * 230 / 300) if reject is None else reject
    downgrade = unqualified - reject
    qualified = inspected - unqualified
    grade_a = int(inspected * 0.48)
    grade_b = qualified - grade_a
    grades = {"A": grade_a, "B": grade_b, "C": downgrade, "REJECT": reject}

    if defect_primary is None:
        low = int(unqualified * 0.78)
        high = int(unqualified * 0.2)
        defect_primary = {
            "CAPACITY_LOW": low, "CAPACITY_HIGH": high,
            "ACIR_HIGH": unqualified - low - high
        }
    total_defects = sum(defect_primary.values())

    if daily is None:
        daily = [
            {"date": "2026-11-%02d" % (index + 1), "qty": 1000,
             "unqualified": 30, "defect_rate_pct": 3.0}
            for index in range(10)
        ]
    values = [day["defect_rate_pct"] for day in daily]

    cabinets = cabinets if cabinets is not None else [
        cabinet(code) for code in CABINET_CODES
    ]
    channels = channels if channels is not None else default_channels()
    scope_batches = batches if batches is not None else [
        {"batch_no": BATCH_NO, "inspected_count": inspected}
    ]

    def stat(average: float, std: float, low: float, high: float):
        return {"avg": average, "std": std, "min": low, "max": high}

    return {
        "kpi": {
            "inspected_count": inspected,
            "qualified_count": qualified,
            "unqualified_count": unqualified,
            "qualified_rate_pct": rate(inspected, qualified),
            "defect_rate_pct": rate(inspected, unqualified),
            "reject_rate_pct": rate(inspected, reject),
            "grade_distribution": grades,
            "grade_pct": {
                grade: rate(inspected, count)
                for grade, count in grades.items()
            },
            "disposal": {
                "PASS": qualified, "DOWNGRADE": downgrade,
                "SCRAP": reject, "RETEST": 0
            }
        },
        "measurement": {
            "primary_model_id": MODEL_ID,
            "models": [
                {
                    "model_id": MODEL_ID,
                    "inspected_count": inspected,
                    "qualified_count": qualified,
                    "unqualified_count": unqualified,
                    "capacity_ah": dict(
                        stat(capacity_avg, capacity_std, 263.5, 300.1),
                        lsl=lsl, usl=usl,
                        cpk=analysis.process_cpk(
                            capacity_avg, capacity_std, lsl, usl
                        )
                    ),
                    "acir_mohm": stat(0.15, 0.025, 0.04, 0.26),
                    "k_mv_h": stat(0.15, 0.045, 0.0002, 0.36),
                    "first_inspected_at": "2026-10-11T05:18:17+08:00",
                    "last_inspected_at": "2026-11-10T20:32:25+08:00"
                }
            ]
        },
        "defect_types": {
            "unqualified_total": total_defects,
            "primary": defect_primary,
            "primary_pct": {
                key: rate(total_defects, value)
                for key, value in defect_primary.items()
            },
            "multi_label": dict(defect_primary),
            "by_grade": {"C": {"CAPACITY_HIGH": downgrade},
                         "REJECT": {"CAPACITY_LOW": reject}}
        },
        "trend": {
            "days": len(daily),
            "slope_pp_per_day": round(
                sum(values) / len(values) - values[0], 4
            ) if values else None,
            "daily": daily
        },
        "equipment": {
            "cabinets": cabinets,
            "channels": channels,
            "cabinet_count": len(cabinets)
        },
        "retest": {
            "retest_cells": retest_cells,
            "retest_rate_pct": rate(inspected, retest_cells),
            "downgraded_after_retest": downgraded,
            "changes": changes or [],
            "changes_truncated": False
        },
        "scope": {
            "batch_no": BATCH_NO,
            "batches": scope_batches,
            "model_ids": [MODEL_ID]
        },
        "data_quality": data_quality or {
            "pending_rows": 0, "inconsistent_rows": 0,
            "models_without_qualified_rule": [],
            "retained_retest_disposal": 0
        },
        "temperature_evidence": (
            temperature if temperature is not None else dict(NO_CURVES)
        )
    }


def collected_fixture(**kwargs: Any) -> Dict[str, Any]:
    """QualityAnalysisService.collect() 的返回结构。"""
    return {
        "metrics": metrics_fixture(**kwargs),
        "rules": [dict(item) for item in RULES],
        "qualified_bounds": [dict(item) for item in QUALIFIED_BOUNDS],
        "timings_ms": {"model_stats": 900, "channel_quality": 1000}
    }


def valid_llm_output(
    findings: List[Dict[str, Any]], evidence_limits: List[Dict[str, Any]]
) -> str:
    """一份必然通过校验的模型输出：只引用存在的发现编号，文字取自输入。"""
    target = next(
        (item for item in findings if item["category"] == "DEFECT_TYPE"), None
    )
    hypotheses = []
    actions = []
    if target is not None:
        hypotheses.append({
            "hypothesis": "可能是化成不充分导致容量偏低",
            "basis_refs": [target["id"]],
            "confidence": "low"
        })
        actions.append({
            "priority": "P2", "target_role": "工艺工程师",
            "action": "核对静置时长与分容截止电压是否与启用的工艺模板一致",
            "related_ref": target["id"]
        })
    return json.dumps({
        "summary": "范围内质量状况整体平稳，主要问题为容量偏低。",
        "key_findings": [
            {"finding_ref": item["id"], "text": item["title"]}
            for item in findings[:3]
        ],
        "root_cause_hypotheses": hypotheses,
        "actions": actions,
        "risks": ["不良类型集中在容量偏低"],
        "data_gaps": [
            limit["detail"] for limit in evidence_limits if limit.get("detail")
        ][:3]
    }, ensure_ascii=False)


class FakeLLMClient:
    """按顺序返回预置结果的假客户端；记录每次调用，便于断言重试与修复。"""

    provider = "openai_compat"

    def __init__(self, outputs: List[Any], model: str = "fake-model"):
        self.outputs = list(outputs)
        self.model = model
        self.calls: List[Dict[str, Any]] = []

    def chat(self, messages, *, timeout):
        self.calls.append({
            "messages": [dict(item) for item in messages],
            "timeout": timeout
        })
        item = self.outputs.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    @property
    def message_counts(self) -> List[int]:
        return [len(call["messages"]) for call in self.calls]


def result(content: str, finish_reason: str = "stop") -> llm_client.LLMResult:
    return llm_client.LLMResult(
        content=content,
        finish_reason=finish_reason,
        usage={"prompt_tokens": 3000, "completion_tokens": 500,
               "total_tokens": 3500}
    )
