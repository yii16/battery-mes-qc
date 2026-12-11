"""LLM 输出校验：可解析 → 结构 → 引用完整性 → 数字溯源 → 内容安全。

任何一层不通过都抛 OutputInvalid，由编排层决定修复重试或降级；
未通过校验的文本绝不返回前端。
"""

import bisect
import json
import math
import re
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

MAX_SUMMARY_CHARS = 120
MAX_ITEM_CHARS = 100
MAX_HYPOTHESIS_CHARS = 160
MAX_ACTION_CHARS = 120
MAX_GAP_CHARS = 80

LIMITS = {
    "key_findings": 5,
    "root_cause_hypotheses": 3,
    "actions": 6,
    "risks": 3,
    "data_gaps": 3
}

ROLES = ("巡检员", "设备工程师", "工艺工程师", "质检员", "系统管理员")
DEFAULT_ROLE = "巡检员"

# 引用的宽松写法：F-01 / F01 / F-1 / f-1 / 1
_REF_RE = re.compile(r"^\s*[fF][-_ ]?(\d{1,3})\s*$|^\s*(\d{1,3})\s*$")
_PRIORITY_RE = re.compile(r"^\s*[pP]?[-_ ]?([123])\s*$")

_URL_RE = re.compile(r"https?://|www\.", re.IGNORECASE)
_CODE_RE = re.compile(
    r"```|<script|\bselect\b.+\bfrom\b|\bdrop\s+table\b|\bdelete\s+from\b"
    r"|\binsert\s+into\b|\bupdate\s+\w+\s+set\b",
    re.IGNORECASE
)
_FORBIDDEN_PHRASES = (
    "直接放行", "修改判定", "修改分选结果", "改为合格", "强制合格", "跳过复测"
)

# 数字溯源：这些片段里的数字不属于“事实数字”，不参与溯源
_IDENTIFIER_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9_.]+)+")
_DATE_RE = re.compile(
    r"\d{4}-\d{1,2}-\d{1,2}(?:T\d{1,2}:\d{2}(?::\d{2})?(?:[+-]\d{2}:?\d{2})?)?"
)
_TIME_RE = re.compile(r"\d{1,2}:\d{2}(?::\d{2})?")
_PRIORITY_TOKEN_RE = re.compile(r"\bP[0-3]\b")
_ENUM_RE = re.compile(r"(?:^|\n)\s*\d{1,2}[.、)）]\s*")
_NUMBER_RE = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
# 紧跟量词的小整数多用于列举（“三个方面”“两条建议”），不参与溯源
_TRIVIAL_INTS = frozenset((0, 1, 2, 3))
_TRIVIAL_SUFFIXES = frozenset("条项类种个方面步级层点")


class OutputInvalid(Exception):
    """输出未通过校验。

    issues：可直接反馈给模型的问题列表；
    detail：结构化明细（未溯源的数字等），用于日志与落库。
    """

    def __init__(
        self, issues: List[str], detail: Optional[Dict[str, Any]] = None
    ) -> None:
        super().__init__("；".join(issues[:3]))
        self.issues = list(issues)
        self.detail = detail or {}


# ----------------------------------------------------------------------
# V1 可解析
# ----------------------------------------------------------------------
def extract_json(text: str) -> Dict[str, Any]:
    """从模型输出中取出 JSON 对象：容忍代码围栏与前后多余文字。"""
    if not isinstance(text, str) or not text.strip():
        raise OutputInvalid(["输出为空"])

    stripped = text.strip()
    candidates: List[str] = [stripped]
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        body = lines[1:]
        if body and body[-1].strip().startswith("```"):
            body = body[:-1]
        candidates.insert(0, "\n".join(body))
    start, end = stripped.find("{"), stripped.rfind("}")
    if start >= 0 and end > start:
        candidates.append(stripped[start:end + 1])

    last_error: Optional[Exception] = None
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except ValueError as exc:
            last_error = exc
            continue
        if isinstance(data, dict):
            return data
        # 部分模型会把对象包进单元素数组：[{...}] → 取出对象
        if (
            isinstance(data, list) and len(data) == 1
            and isinstance(data[0], dict)
        ):
            return data[0]
        last_error = ValueError("最外层不是 JSON 对象")

    if last_error is None:
        raise OutputInvalid(["无法从输出中解析出 JSON 对象"])
    raise OutputInvalid([
        "无法从输出中解析出 JSON 对象：%s" % str(last_error)[:80]
    ])


# ----------------------------------------------------------------------
# 数字溯源
# ----------------------------------------------------------------------
def _numeric_candidates(value: float) -> Iterable[float]:
    """一个输入数值允许被引用的写法：原值、绝对值、0~3 位小数舍入、比例与百分数互换。"""
    yield value
    yield abs(value)
    for digits in range(0, 4):
        yield round(value, digits)
    yield value * 100.0
    yield value / 100.0


def iter_numbers(text: str) -> Iterable[Tuple[str, float, int]]:
    """提取文本中的事实数字：(原文, 数值, 小数位数)。跳过编号、日期、时间等。"""
    if not text:
        return
    cleaned = _IDENTIFIER_RE.sub(" ", text)
    cleaned = _DATE_RE.sub(" ", cleaned)
    cleaned = _TIME_RE.sub(" ", cleaned)
    cleaned = _PRIORITY_TOKEN_RE.sub(" ", cleaned)
    cleaned = _ENUM_RE.sub("\n", cleaned)

    for match in _NUMBER_RE.finditer(cleaned):
        # 量词前允许有空格（“3 个方面”）
        following = cleaned[match.end():match.end() + 2].lstrip()[:1]
        token = match.group(0)
        value = float(token.replace(",", ""))
        if (value in _TRIVIAL_INTS and "." not in token
                and following in _TRIVIAL_SUFFIXES):
            continue
        decimals = len(token.split(".", 1)[1]) if "." in token else 0
        yield token, value, decimals


class NumberGrounding:
    """数字溯源：输出文本里的每个数字都必须能在输入上下文中找到。

    候选集同时覆盖上下文中的数值字段与文本字段（标题、数据缺口说明）里的数字，
    因为模型会合法地转述这些文本。
    """

    def __init__(self, context: Dict[str, Any]) -> None:
        values: Set[float] = set()
        self._collect(context, values)
        self.values: List[float] = sorted(values)

    @classmethod
    def _collect(cls, node: Any, values: Set[float]) -> None:
        if isinstance(node, bool):
            return
        if isinstance(node, (int, float)):
            if math.isfinite(node):
                for candidate in _numeric_candidates(float(node)):
                    values.add(candidate)
        elif isinstance(node, str):
            for _token, value, _decimals in iter_numbers(node):
                values.add(value)
        elif isinstance(node, dict):
            for item in node.values():
                cls._collect(item, values)
        elif isinstance(node, (list, tuple)):
            for item in node:
                cls._collect(item, values)

    def has(self, value: float, decimals: int = 0) -> bool:
        tolerance = 0.5 * (10.0 ** (-decimals)) + 1e-9
        index = bisect.bisect_left(self.values, value - tolerance)
        return index < len(self.values) and self.values[index] <= value + tolerance

    def check_text(self, text: str) -> List[Dict[str, str]]:
        """返回文本中无法溯源的数字（按原文去重）。"""
        missing: List[Dict[str, str]] = []
        seen: Set[str] = set()
        for token, value, decimals in iter_numbers(text):
            if token in seen:
                continue
            seen.add(token)
            if not self.has(value, decimals):
                missing.append({"token": token})
        return missing


# ----------------------------------------------------------------------
# V2 结构（宽松归一化）与 V3 引用完整性
# ----------------------------------------------------------------------
def _clip(value: Any, limit: int) -> str:
    text = "" if value is None else str(value)
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    if str(value).strip():
        return [value]
    return []


def _normalize_ref(value: Any) -> Optional[str]:
    """把各种写法归一为 F-xx；无法识别返回 None（是否存在的判断在调用处）。"""
    if value is None or isinstance(value, bool):
        return None
    match = _REF_RE.match(str(value))
    if not match:
        return None
    return "F-%02d" % int(match.group(1) or match.group(2))


def _normalize_role(value: Any) -> str:
    text = _clip(value, 20)
    for role in ROLES:
        if role in text:
            return role
    for role in ROLES:
        if role[:2] in text:
            return role
    return DEFAULT_ROLE


def _normalize_priority(value: Any) -> str:
    match = _PRIORITY_RE.match(str(value)) if value is not None else None
    return "P%s" % match.group(1) if match else "P2"


def _normalize_confidence(value: Any) -> str:
    text = _clip(value, 12).lower()
    if "high" in text or "高" in text:
        return "high"
    if "medium" in text or "中" in text:
        return "medium"
    return "low"


def normalize_narrative(
    data: Dict[str, Any],
    finding_ids: FrozenSet[str],
    finding_titles: Dict[str, str]
) -> Tuple[Dict[str, Any], List[str]]:
    """把模型输出整理成契约结构。

    宽松处理：超长文本截断、超量条目只保留前若干条、角色与优先级归一；
    记为问题的只有：缺少 summary、引用无法识别或指向不存在的发现、假设没有依据。
    """
    issues: List[str] = []

    def ref_of(value: Any, field: str) -> Optional[str]:
        candidate = _normalize_ref(value)
        if candidate is None:
            issues.append("%s 不是有效的发现编号：%s" % (field, _clip(value, 20) or "空"))
            return None
        if candidate not in finding_ids:
            issues.append("%s 引用了不存在的发现 %s" % (field, candidate))
            return None
        return candidate

    summary = _clip(data.get("summary"), MAX_SUMMARY_CHARS)
    if not summary:
        issues.append("缺少 summary（一句话总体评价）")

    key_findings = []
    for item in _as_list(data.get("key_findings"))[:LIMITS["key_findings"]]:
        if isinstance(item, str):
            # 纯字符串：写得像发现编号就当引用，否则只是没有编号的说明
            item = ({"finding_ref": item} if _normalize_ref(item) is not None
                    else {"text": item, "finding_ref": None})
        if not isinstance(item, dict):
            continue
        ref = ref_of(
            item.get("finding_ref", item.get("ref")), "key_findings.finding_ref"
        )
        if ref is None:
            continue
        text = _clip(item.get("text"), MAX_ITEM_CHARS) or finding_titles.get(ref, "")
        if text:
            key_findings.append({"finding_ref": ref, "text": text})

    hypotheses = []
    for item in _as_list(
        data.get("root_cause_hypotheses")
    )[:LIMITS["root_cause_hypotheses"]]:
        if isinstance(item, str):
            item = {"hypothesis": item}
        if not isinstance(item, dict):
            continue
        text = _clip(item.get("hypothesis"), MAX_HYPOTHESIS_CHARS)
        if not text:
            continue
        basis: List[str] = []
        for raw in _as_list(item.get("basis_refs", item.get("basis")))[:5]:
            ref = ref_of(raw, "root_cause_hypotheses.basis_refs")
            if ref is not None and ref not in basis:
                basis.append(ref)
        if not basis:
            issues.append("root_cause_hypotheses 中“%s…”没有有效的 basis_refs" % text[:20])
            continue
        hypotheses.append({
            "hypothesis": text,
            "basis_refs": basis,
            "confidence": _normalize_confidence(item.get("confidence"))
        })

    actions = []
    for item in _as_list(data.get("actions"))[:LIMITS["actions"]]:
        if isinstance(item, str):
            item = {"action": item}
        if not isinstance(item, dict):
            continue
        text = _clip(item.get("action"), MAX_ACTION_CHARS)
        if not text:
            continue
        related: Optional[str] = None
        if item.get("related_ref") not in (None, ""):
            related = ref_of(item.get("related_ref"), "actions.related_ref")
            if related is None:
                continue
        actions.append({
            "priority": _normalize_priority(item.get("priority")),
            "target_role": _normalize_role(item.get("target_role")),
            "action": text,
            "related_ref": related
        })

    risks = [
        text for text in (
            _clip(item, MAX_ITEM_CHARS)
            for item in _as_list(data.get("risks"))[:LIMITS["risks"]]
        ) if text
    ]
    data_gaps = [
        text for text in (
            _clip(item, MAX_GAP_CHARS)
            for item in _as_list(data.get("data_gaps"))[:LIMITS["data_gaps"]]
        ) if text
    ]

    narrative = {
        "source": "llm",
        "summary": summary,
        "key_findings": key_findings,
        "root_cause_hypotheses": hypotheses,
        "actions": actions,
        "risks": risks,
        "data_gaps": data_gaps
    }
    return narrative, issues


# ----------------------------------------------------------------------
# V4 数字溯源与 V5 内容安全
# ----------------------------------------------------------------------
def _narrative_texts(narrative: Dict[str, Any]) -> Iterable[Tuple[str, str]]:
    yield "summary", narrative["summary"]
    for index, item in enumerate(narrative["key_findings"]):
        yield "key_findings[%d].text" % index, item["text"]
    for index, item in enumerate(narrative["root_cause_hypotheses"]):
        yield "root_cause_hypotheses[%d].hypothesis" % index, item["hypothesis"]
    for index, item in enumerate(narrative["actions"]):
        yield "actions[%d].action" % index, item["action"]
    for field in ("risks", "data_gaps"):
        for index, item in enumerate(narrative[field]):
            yield "%s[%d]" % (field, index), item


def check_numbers(
    narrative: Dict[str, Any], grounding: NumberGrounding
) -> Tuple[List[Dict[str, str]], List[str]]:
    """返回 (未溯源数字明细, 反馈给模型的问题列表)。"""
    unverified: List[Dict[str, str]] = []
    issues: List[str] = []
    for location, text in _narrative_texts(narrative):
        for item in grounding.check_text(text):
            unverified.append({"location": location, "token": item["token"]})
            issues.append(
                "%s 中的数字 %s 没有出现在输入里，请改用输入中的数字或删除"
                % (location, item["token"])
            )
    return unverified, issues


def check_content_safety(narrative: Dict[str, Any]) -> List[str]:
    issues: List[str] = []
    for location, text in _narrative_texts(narrative):
        if _URL_RE.search(text):
            issues.append("%s 不得包含网址" % location)
        if _CODE_RE.search(text):
            issues.append("%s 不得包含代码或 SQL" % location)
        for phrase in _FORBIDDEN_PHRASES:
            if phrase in text:
                issues.append("%s 不得出现越权措辞“%s”" % (location, phrase))
    return issues


# ----------------------------------------------------------------------
# 主入口
# ----------------------------------------------------------------------
def validate_narrative(
    raw_text: str,
    *,
    finding_ids: Iterable[str],
    finding_titles: Dict[str, str],
    grounding: NumberGrounding
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """完整校验模型输出；通过返回 (narrative, 校验明细)，否则抛 OutputInvalid。

    finding_titles：发现编号 → 标题，模型只给编号没写说明时用它补默认说明。
    """
    identifiers = frozenset(finding_ids)
    if not identifiers:
        raise OutputInvalid(["没有可供引用的发现"])

    data = extract_json(raw_text or "")
    narrative, issues = normalize_narrative(data, identifiers, finding_titles)

    unverified, number_issues = check_numbers(narrative, grounding)
    issues.extend(number_issues)
    issues.extend(check_content_safety(narrative))

    if issues:
        raise OutputInvalid(
            issues,
            detail={"unverified_numbers": unverified, "issues": issues[:12]}
        )

    return narrative, {
        "passed": True,
        "unverified_numbers": [],
        "dangling_refs": []
    }
