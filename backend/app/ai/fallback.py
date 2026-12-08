"""规则版简报：LLM 不可用或输出不合格时的降级输出。

与 LLM 输出结构完全相同（narrative.source = "rules"），前端只维护一套渲染逻辑。
文字由发现列表、KPI 与建议动作库确定性拼出，所有数字都来自后端计算结果。
"""

from typing import Any, Dict, List, Optional

from app.ai.analysis import fmt
from app.ai.suggest_library import SUGGEST_LIBRARY, actions_for_findings, key_for_finding

MAX_KEY_FINDINGS = 4
MAX_HYPOTHESES = 3
MAX_RISKS = 3
MAX_GAPS = 3


def scope_label(scope_type: str, batch_no: Optional[str]) -> str:
    if scope_type == "batch":
        return "批次 %s 范围内" % batch_no
    return "全局范围内"


def build_fallback_narrative(
    *,
    scope_type: str,
    batch_no: Optional[str],
    kpi: Dict[str, Any],
    findings: List[Dict[str, Any]],
    evidence_limits: List[Dict[str, Any]],
    include_suggestions: bool = True
) -> Dict[str, Any]:
    grades = kpi.get("grade_distribution") or {}
    summary = (
        "%s共 %d 颗电芯完成最终检测，合格率 %s%%，不良率 %s%%"
        "（降级 %d 颗、报废 %d 颗）。"
        % (
            scope_label(scope_type, batch_no),
            int(kpi.get("inspected_count") or 0),
            fmt(kpi.get("qualified_rate_pct")),
            fmt(kpi.get("defect_rate_pct")),
            int(grades.get("C") or 0),
            int(grades.get("REJECT") or 0)
        )
    )
    level = next(
        (finding for finding in findings if finding.get("category") == "DEFECT_LEVEL"),
        None
    )
    if level:
        summary += level["title"] + "。"

    # 关键发现：先取需要关注的（high/medium/low），再补信息性发现；总体评价已含不良率水平
    notable = [
        finding for finding in findings
        if finding.get("severity") in ("high", "medium", "low")
        and finding.get("category") != "DEFECT_LEVEL"
    ]
    informational = [
        finding for finding in findings
        if finding.get("severity") == "info"
        and finding.get("category") not in ("DEFECT_LEVEL", "INSUFFICIENT_SAMPLE")
    ]
    key_findings = [
        {"finding_ref": finding["id"], "text": finding["title"]}
        for finding in (notable + informational)[:MAX_KEY_FINDINGS]
    ]

    hypotheses = []
    for finding in findings:
        key = key_for_finding(finding)
        if key is None or key not in SUGGEST_LIBRARY or finding.get("severity") == "info":
            continue
        if any(item["_key"] == key for item in hypotheses):
            continue
        causes = SUGGEST_LIBRARY[key]["causes"]
        hypotheses.append({
            "_key": key,
            "hypothesis": "可能原因：" + "；".join(causes[:2]),
            "basis_refs": [finding["id"]],
            "confidence": "low"
        })
    hypotheses = hypotheses[:MAX_HYPOTHESES]
    for item in hypotheses:
        item.pop("_key", None)

    actions = actions_for_findings(findings) if include_suggestions else []

    risks = [
        finding["title"] for finding in findings
        if finding.get("severity") in ("high", "medium")
    ][:MAX_RISKS]

    data_gaps = [
        limit.get("detail") for limit in evidence_limits if limit.get("detail")
    ][:MAX_GAPS]

    return {
        "source": "rules",
        "summary": summary,
        "key_findings": key_findings,
        "root_cause_hypotheses": hypotheses,
        "actions": actions,
        "risks": risks,
        "data_gaps": data_gaps
    }
