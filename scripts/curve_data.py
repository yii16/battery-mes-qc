"""曲线模拟数据公共库（第三阶段）。

职责：
- 解析 A 导出的“电芯 + 绑定”身份文件（CSV / JSON / JSONL）；
- 根据 process_templates 中的启用模板生成工步采样点；
- 解析外部曲线文件（供 import_curves.py 使用）；
- 对 MongoDB 中的曲线文档做只读质量校验。

边界：
- 不访问 Vastbase；
- 不自行生成 cell_code / bind_id，身份必须来自 A 的导出或测试夹具；
- 所有随机性由固定种子决定，重复执行生成完全相同的数据。
"""

import csv
import hashlib
import json
import math
import re
import sys
from typing import Any, Dict, Iterator, List, Optional, Tuple

import numpy as np
from pydantic import ValidationError

from app.schemas.curve import CODE_PATTERN, CurveCreate

PROCESS_TYPES = ("FORMATION", "GRADING")

# 单个文档最多生成 20000 个采样点；超出时自动增大采样间隔
MAX_GENERATED_POINTS = 20000

IDENTITY_REQUIRED_FIELDS = (
    "cell_code",
    "batch_no",
    "process_type"
)

REQUIRED_DOCUMENT_FIELDS = (
    "cell_code",
    "batch_no",
    "bind_id",
    "process_type",
    "step_no",
    "sampling_interval_ms",
    "units",
    "points"
)

DOCUMENT_FIELDS = (
    "cell_code",
    "batch_no",
    "bind_id",
    "process_type",
    "step_no",
    "step_name",
    "step_status",
    "sampling_interval_ms",
    "units",
    "points",
    "equipment_code",
    "operator"
)

_CODE_RE = re.compile(CODE_PATTERN)


class CurveDataError(ValueError):
    """输入/模板/生成阶段的业务错误。"""

    def __init__(self, message: str, details: Optional[Any] = None):
        super().__init__(message)
        self.details = details


# ----------------------------------------------------------------------
# 身份文件解析
# ----------------------------------------------------------------------
def _clean_string(value: Any) -> str:
    return "" if value is None else str(value).strip()


def normalize_identity(
    row: Dict[str, Any],
    index: int,
    default_model_id: Optional[str] = None
) -> Dict[str, Any]:
    """校验并规范化一条身份记录。"""

    if not isinstance(row, dict):
        raise CurveDataError("第 %d 条身份不是对象" % index)

    identity: Dict[str, Any] = {
        "cell_code": _clean_string(row.get("cell_code")),
        "batch_no": _clean_string(row.get("batch_no")),
        "process_type": _clean_string(row.get("process_type")).upper(),
        "model_id": _clean_string(row.get("model_id")) or (default_model_id or ""),
        "equipment_code": _clean_string(row.get("equipment_code")) or None,
        "operator": _clean_string(row.get("operator")) or None
    }

    missing = [
        field for field in IDENTITY_REQUIRED_FIELDS
        if identity.get(field) in (None, "")
    ]
    if not identity["model_id"]:
        missing.append("model_id")
    if missing:
        raise CurveDataError(
            "第 %d 条身份缺少字段：%s" % (index, ", ".join(missing)),
            details=row
        )

    for field in ("cell_code", "batch_no"):
        if not _CODE_RE.match(identity[field]):
            raise CurveDataError(
                "第 %d 条身份 %s 格式非法：%s"
                % (index, field, identity[field]),
                details=row
            )

    if identity["process_type"] not in PROCESS_TYPES:
        raise CurveDataError(
            "第 %d 条身份 process_type 必须是 FORMATION 或 GRADING，实际为 %s"
            % (index, identity["process_type"]),
            details=row
        )

    try:
        identity["bind_id"] = int(row.get("bind_id"))
    except (TypeError, ValueError):
        raise CurveDataError(
            "第 %d 条身份 bind_id 必须是正整数：%r"
            % (index, row.get("bind_id")),
            details=row
        )

    if identity["bind_id"] <= 0:
        raise CurveDataError(
            "第 %d 条身份 bind_id 必须大于 0：%s"
            % (index, identity["bind_id"]),
            details=row
        )

    if len(identity["model_id"]) > 32:
        raise CurveDataError(
            "第 %d 条身份 model_id 超过 32 字符" % index,
            details=row
        )

    for field in ("equipment_code", "operator"):
        value = identity[field]
        if value is not None and len(value) > 32:
            raise CurveDataError(
                "第 %d 条身份 %s 超过 32 字符" % (index, field),
                details=row
            )

    return identity


def _read_rows(path: str) -> List[Dict[str, Any]]:
    if path == "-":
        text = sys.stdin.read()
        suffix = ".json"
    else:
        suffix = path.lower()
        with open(path, "r", encoding="utf-8-sig") as handle:
            text = handle.read()

    if suffix.endswith(".jsonl") or suffix.endswith(".ndjson"):
        rows = []
        for line_no, line in enumerate(text.splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise CurveDataError(
                    "第 %d 行 JSON 解析失败：%s" % (line_no, exc)
                )
        return rows

    if suffix.endswith(".csv"):
        reader = csv.DictReader(text.splitlines())
        return [dict(row) for row in reader]

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CurveDataError("JSON 解析失败：%s" % exc)

    if isinstance(payload, dict):
        payload = payload.get("identities", payload.get("items", []))
    if not isinstance(payload, list):
        raise CurveDataError("身份文件必须是 JSON 数组或 {\"identities\": [...]}")

    return payload


def load_identities(
    path: str,
    model_id: Optional[str] = None,
    process_type: Optional[str] = None,
    limit: Optional[int] = None
) -> Dict[str, Any]:
    """读取身份文件，返回 {identities, report}。

    重复键 (cell_code, process_type, bind_id) 会被去重；
    同一键但 batch_no/model_id 不一致时视为错误。
    """

    rows = _read_rows(path)

    identities: Dict[Tuple[str, str, int], Dict[str, Any]] = {}
    duplicates = 0
    filtered = 0

    for index, row in enumerate(rows, start=1):
        identity = normalize_identity(row, index, default_model_id=model_id)

        if process_type and identity["process_type"] != process_type:
            filtered += 1
            continue

        key = (
            identity["cell_code"],
            identity["process_type"],
            identity["bind_id"]
        )

        existing = identities.get(key)
        if existing is not None:
            duplicates += 1
            if (
                existing["batch_no"] != identity["batch_no"]
                or existing["model_id"] != identity["model_id"]
            ):
                raise CurveDataError(
                    "第 %d 条身份与前面的记录键相同但批次/型号不一致：%s"
                    % (index, key),
                    details={"existing": existing, "current": identity}
                )
            continue

        identities[key] = identity

    values = sorted(
        identities.values(),
        key=lambda item: (
            item["batch_no"], item["cell_code"],
            item["process_type"], item["bind_id"]
        )
    )

    limited = 0
    if limit is not None and limit > 0 and len(values) > limit:
        limited = len(values) - limit
        values = values[:limit]

    return {
        "identities": values,
        "report": {
            "rows": len(rows),
            "loaded": len(values),
            "duplicates": duplicates,
            "filtered": filtered,
            "limited": limited
        }
    }


# ----------------------------------------------------------------------
# 曲线模拟
# ----------------------------------------------------------------------
def _seed_int(*parts: Any) -> int:
    raw = "|".join(str(part) for part in parts).encode("utf-8")
    return int.from_bytes(hashlib.sha256(raw).digest()[:8], "big")


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _effective_sampling(
    duration_s: float,
    interval_ms: int
) -> Tuple[int, int]:
    """返回 (采样间隔ms, 点数)，保证点数不超过 MAX_GENERATED_POINTS。"""

    interval_ms = int(interval_ms)
    n = int(math.floor(duration_s * 1000.0 / interval_ms)) + 1
    if n < 2:
        n = 2

    if n > MAX_GENERATED_POINTS:
        interval_ms = int(
            math.ceil(duration_s * 1000.0 / (MAX_GENERATED_POINTS - 1))
        )
        n = int(math.floor(duration_s * 1000.0 / interval_ms)) + 1

    return max(interval_ms, 10), max(n, 2)


def estimate_point_count(duration_s: float, interval_ms: int) -> int:
    """估算单个工步的采样点数（与生成逻辑一致）。"""

    _, count = _effective_sampling(float(duration_s), int(interval_ms))
    return count


def step_duration(step: Dict[str, Any]) -> float:
    """工步时长：优先模板 duration_s，缺失时按电流估算。"""

    return max(float(step.get("duration_s") or _fallback_duration(step)), 60.0)


def _fallback_duration(step: Dict[str, Any]) -> float:
    current = abs(float(step.get("current_a") or 0.0))
    if current <= 0:
        return 900.0
    duration = 280.0 * 3600.0 / current
    return float(min(max(duration, 600.0), 7200.0))


def _voltage_target(
    mode: str,
    voltage: float,
    current_a: float,
    vmin: float,
    vmax: float
) -> float:
    if mode == "CV_CHARGE":
        return vmax - 0.005

    if mode == "REST":
        return 3.30 + (voltage - 3.30) * 0.15

    if mode == "CC_CHARGE":
        delta = 0.35 * math.sqrt(max(current_a, 0.1) / 28.0)
        return voltage + delta

    if mode == "CC_DISCHARGE":
        delta = 0.60 * math.sqrt(max(abs(current_a), 0.1) / 56.0)
        return voltage - delta

    return voltage


def simulate_step(
    identity: Dict[str, Any],
    step: Dict[str, Any],
    seed: int,
    voltage_start: float,
    temperature_start: float,
    ambient_c: float
) -> Tuple[Dict[str, Any], float, float]:
    """生成一个工步文档，返回 (document, 结束电压, 结束温度)。"""

    mode = step["mode"]
    current_a = float(step.get("current_a") or 0.0)
    vmin = float(step["voltage_min_v"])
    vmax = float(step["voltage_max_v"])
    tmin = float(step.get("temperature_min_c", -20))
    tmax = float(step.get("temperature_max_c", 60))

    duration_s = step_duration(step)

    interval_ms, point_count = _effective_sampling(
        duration_s, int(step.get("sampling_interval_ms") or 5000)
    )

    rng = np.random.default_rng(_seed_int(
        seed, identity["cell_code"], identity["process_type"],
        identity["bind_id"], step["step_no"]
    ))

    elapsed = np.arange(point_count, dtype=float) * (interval_ms / 1000.0)
    progress = elapsed / duration_s if duration_s > 0 else np.zeros_like(elapsed)

    # 电压：从当前状态平滑过渡到目标值
    target = _voltage_target(mode, voltage_start, current_a, vmin, vmax)
    target = _clamp(target, vmin, vmax)

    if mode == "CV_CHARGE":
        shape = 1.0 - np.exp(-8.0 * progress)
    elif mode == "REST":
        shape = 1.0 - np.exp(-1.5 * progress)
    else:
        shape = 1.0 - np.exp(-4.0 * progress)

    voltage = voltage_start + (target - voltage_start) * shape
    voltage = voltage + rng.normal(0.0, 0.0005, point_count)
    voltage = np.clip(voltage, vmin, vmax)

    # 电流：CC 恒定、CV 衰减、REST 为 0
    if mode == "REST":
        current = np.zeros(point_count, dtype=float)
    elif mode == "CV_CHARGE":
        current = abs(current_a) * np.exp(-3.0 * progress)
        current = np.maximum(current, 0.01)
    else:
        current = np.full(point_count, current_a, dtype=float)
        current = current + rng.normal(
            0.0, max(abs(current_a) * 0.003, 0.02), point_count
        )
        current = np.clip(current, -5000.0, 5000.0)

    # 温度：大电流步骤升温，静置向环境温度回落
    if mode == "REST":
        temperature = temperature_start + (
            ambient_c - temperature_start
        ) * shape
    else:
        heat = 4.0 * min(abs(current_a) / 60.0, 1.5)
        target_temp = ambient_c + heat
        temperature = temperature_start + (
            target_temp - temperature_start
        ) * shape

    temperature = temperature + rng.normal(0.0, 0.05, point_count)
    temperature = np.clip(temperature, tmin, tmax)

    points = [
        {
            "elapsed_s": round(float(elapsed[index]), 3),
            "voltage_v": round(float(voltage[index]), 4),
            "current_a": round(float(current[index]), 3),
            "temperature_c": round(float(temperature[index]), 2)
        }
        for index in range(point_count)
    ]

    document = {
        "cell_code": identity["cell_code"],
        "batch_no": identity["batch_no"],
        "bind_id": identity["bind_id"],
        "process_type": identity["process_type"],
        "step_no": int(step["step_no"]),
        "step_name": step.get("step_name"),
        "step_status": "COMPLETED",
        "sampling_interval_ms": interval_ms,
        "units": {
            "voltage": "V",
            "current": "A",
            "temperature": "C",
            "elapsed": "s"
        },
        "points": points,
        "equipment_code": identity.get("equipment_code"),
        "operator": identity.get("operator")
    }

    return document, float(voltage[-1]), float(temperature[-1])


def iter_identity_documents(
    identity: Dict[str, Any],
    template: Dict[str, Any],
    seed: int
) -> Iterator[Dict[str, Any]]:
    """按模板工步顺序生成一颗电芯的一次工序曲线。"""

    steps = sorted(
        template.get("steps") or [],
        key=lambda item: int(item["step_no"])
    )
    if not steps:
        raise CurveDataError(
            "模板 %s v%s 没有工步"
            % (template.get("template_code"), template.get("version"))
        )

    if identity["process_type"] == "FORMATION":
        voltage = _clamp(3.10 + np.random.default_rng(
            _seed_int(seed, identity["cell_code"], "start-voltage")
        ).normal(0.0, 0.04), 2.6, 3.5)
    else:
        voltage = _clamp(3.30 + np.random.default_rng(
            _seed_int(seed, identity["cell_code"], "start-voltage")
        ).normal(0.0, 0.03), 2.8, 3.55)

    ambient = _clamp(float(np.random.default_rng(
        _seed_int(seed, identity["cell_code"], "ambient")
    ).normal(25.0, 1.5)), 18.0, 30.0)
    temperature = ambient

    for step in steps:
        step = dict(step)
        if not step.get("sampling_interval_ms"):
            step["sampling_interval_ms"] = template.get(
                "sampling_interval_ms", 5000
            )

        document, voltage, temperature = simulate_step(
            identity=identity,
            step=step,
            seed=seed,
            voltage_start=voltage,
            temperature_start=temperature,
            ambient_c=ambient
        )
        yield document


def build_curve_documents(
    identity: Dict[str, Any],
    template: Dict[str, Any],
    seed: int = 20261110
) -> List[Dict[str, Any]]:
    """生成并校验一颗电芯的曲线文档列表（测试/预览使用）。"""

    documents = []
    for document in iter_identity_documents(identity, template, seed):
        CurveCreate.model_validate(document)
        documents.append(document)
    return documents


# ----------------------------------------------------------------------
# 外部曲线文件解析（import_curves.py）
# ----------------------------------------------------------------------
def load_curve_file(path: str) -> Dict[str, Any]:
    """读取 JSON / JSONL 曲线文件并校验，返回 documents + errors。"""

    if path == "-":
        suffix = ".json"
        text = sys.stdin.read()
    else:
        suffix = path.lower()
        with open(path, "r", encoding="utf-8-sig") as handle:
            text = handle.read()

    raw_items: List[Tuple[int, Any]] = []

    if suffix.endswith(".jsonl") or suffix.endswith(".ndjson"):
        for line_no, line in enumerate(text.splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            try:
                raw_items.append((line_no, json.loads(line)))
            except json.JSONDecodeError as exc:
                raw_items.append((line_no, exc))
    else:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise CurveDataError("JSON 解析失败：%s" % exc)

        if isinstance(payload, dict):
            payload = payload.get("curves", payload.get("items", []))
        if not isinstance(payload, list):
            raise CurveDataError(
                "曲线文件必须是 JSON 数组或 {\"curves\": [...]}"
            )
        raw_items = list(enumerate(payload, start=1))

    documents = []
    errors = []

    for index, item in raw_items:
        if isinstance(item, Exception):
            errors.append({"index": index, "error": str(item)})
            continue
        try:
            model = CurveCreate.model_validate(item)
        except ValidationError as exc:
            errors.append({
                "index": index,
                "error": "; ".join(
                    "%s: %s" % (
                        ".".join(str(part) for part in err.get("loc", [])),
                        err.get("msg", "")
                    )
                    for err in exc.errors()[:3]
                )
            })
            continue
        documents.append(model.model_dump())

    return {"documents": documents, "errors": errors}


# ----------------------------------------------------------------------
# 文档校验（validate_curves.py）
# ----------------------------------------------------------------------
def validate_document(document: Dict[str, Any]) -> List[str]:
    """校验一条 MongoDB 曲线文档，返回问题列表（空表示通过）。"""

    issues = []

    missing = [
        field for field in REQUIRED_DOCUMENT_FIELDS if field not in document
    ]
    if missing:
        issues.append("缺少字段：%s" % ", ".join(missing))

    payload = {
        field: document[field]
        for field in DOCUMENT_FIELDS
        if field in document and document[field] is not None
    }
    if "step_name" in document and document["step_name"] is None:
        payload["step_name"] = None
    if "equipment_code" in document and document["equipment_code"] is None:
        payload["equipment_code"] = None
    if "operator" in document and document["operator"] is None:
        payload["operator"] = None

    try:
        CurveCreate.model_validate(payload)
    except ValidationError as exc:
        issues.append(
            "Schema 校验失败：%s" % "; ".join(
                "%s: %s" % (
                    ".".join(str(part) for part in err.get("loc", [])),
                    err.get("msg", "")
                )
                for err in exc.errors()[:3]
            )
        )
        return issues

    points = document.get("points") or []
    stored_count = document.get("point_count")
    if stored_count is not None and int(stored_count) != len(points):
        issues.append(
            "point_count=%s 与实际采样点 %d 不一致"
            % (stored_count, len(points))
        )

    stored_duration = document.get("duration_s")
    if points and stored_duration is not None:
        actual = float(points[-1]["elapsed_s"]) - float(points[0]["elapsed_s"])
        if abs(actual - float(stored_duration)) > 0.01:
            issues.append(
                "duration_s=%s 与实际跨度 %.3f 不一致"
                % (stored_duration, actual)
            )

    if "created_at" not in document:
        issues.append("缺少 created_at")

    if not isinstance(document.get("is_archived", False), bool):
        issues.append("is_archived 必须是布尔值")

    return issues
