"""工艺参数模板模拟数据生成器（B 第三阶段）。

范围与边界：
- 只使用 B 负责的 MongoDB process_templates 集合；
- 不访问、不修改 Vastbase，不生成依赖 bind_id 的曲线；
- 不新增模板字段：工步切换条件由现有 mode + duration_s + 电压上下限表达；
- 不自动清空集合、不删除历史版本；
- 默认 dry-run，只有显式 --apply 才写入。

数据说明：
所有参数均为课程演示用模拟值，按固定随机种子生成，
不是任何真实厂家的工艺标准。型号参数取自 A 的演示主数据
MODEL-LFP-280A（标称 280Ah，充电截止 3.65V，放电截止 2.5V）。

用法（项目根目录）：
    .venv/Scripts/python.exe scripts/generate_templates.py            # dry-run
    .venv/Scripts/python.exe scripts/generate_templates.py --apply    # 写入
    .venv/Scripts/python.exe scripts/generate_templates.py --json     # 机器可读
    .venv/Scripts/python.exe scripts/generate_templates.py --seed 42 --apply
"""

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_DIR / "backend"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND_DIR / ".env")

from app.core.errors import AppError  # noqa: E402
from app.db.mongodb import mongodb  # noqa: E402
from app.schemas.template import TemplateCreate  # noqa: E402
from app.services.template_service import TemplateService  # noqa: E402

# 固定种子：保证同样的命令生成同样的模板内容
DEFAULT_SEED = 20261110

MODEL_ID = "MODEL-LFP-280A"
NOMINAL_CAPACITY_AH = 280.0
CHARGE_CUTOFF_V = 3.65
DISCHARGE_CUTOFF_V = 2.5
VOLTAGE_FLOOR_V = 2.5
VOLTAGE_CEILING_V = 3.65
TEMP_MIN_C = 10.0

DISCLAIMER = (
    "课程演示用模拟工艺参数，由固定随机种子生成；"
    "不是真实厂家工艺标准，不可用于实际生产。"
)

# 版本画像：演示“工艺迭代”，新版本启用时由 TemplateService 自动停用旧版本
VERSION_PROFILES = {
    1: {
        "label": "初始工艺",
        "current_scale": 0.90,
        "duration_scale": 1.00,
        "temperature_max_c": 45.0,
        "sampling_interval_ms": 5000
    },
    2: {
        "label": "参数优化",
        "current_scale": 1.00,
        "duration_scale": 0.90,
        "temperature_max_c": 42.0,
        "sampling_interval_ms": 5000
    },
    3: {
        "label": "量产稳定版",
        "current_scale": 1.10,
        "duration_scale": 0.85,
        "temperature_max_c": 40.0,
        "sampling_interval_ms": 2000
    }
}

# c_rate 为相对 280Ah 的倍率；正=充电，负=放电（REST 固定 0）
BASE_FORMATION_STEPS = [
    {"step_name": "静置预热", "mode": "REST", "c_rate": 0.0,
     "duration_s": 600, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
    {"step_name": "小电流恒流充电", "mode": "CC_CHARGE", "c_rate": 0.02,
     "duration_s": 3600, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
    {"step_name": "恒流充电", "mode": "CC_CHARGE", "c_rate": 0.05,
     "duration_s": 7200, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
    {"step_name": "恒压充电", "mode": "CV_CHARGE", "c_rate": 0.01,
     "duration_s": 1800, "voltage_min_v": 3.60, "voltage_max_v": 3.65},
    {"step_name": "静置", "mode": "REST", "c_rate": 0.0,
     "duration_s": 900, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
    {"step_name": "恒流放电", "mode": "CC_DISCHARGE", "c_rate": 0.05,
     "duration_s": 3600, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
    {"step_name": "静置", "mode": "REST", "c_rate": 0.0,
     "duration_s": 900, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
    {"step_name": "恒流充电", "mode": "CC_CHARGE", "c_rate": 0.10,
     "duration_s": 7200, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
    {"step_name": "恒压充电", "mode": "CV_CHARGE", "c_rate": 0.01,
     "duration_s": 1800, "voltage_min_v": 3.60, "voltage_max_v": 3.65},
    {"step_name": "静置", "mode": "REST", "c_rate": 0.0,
     "duration_s": 1800, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
]

BASE_GRADING_STEPS = [
    {"step_name": "静置", "mode": "REST", "c_rate": 0.0,
     "duration_s": 600, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
    {"step_name": "恒流放电", "mode": "CC_DISCHARGE", "c_rate": 0.20,
     "duration_s": 7200, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
    {"step_name": "静置", "mode": "REST", "c_rate": 0.0,
     "duration_s": 900, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
    {"step_name": "恒流充电", "mode": "CC_CHARGE", "c_rate": 0.20,
     "duration_s": 7200, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
    {"step_name": "恒压充电", "mode": "CV_CHARGE", "c_rate": 0.02,
     "duration_s": 1800, "voltage_min_v": 3.60, "voltage_max_v": 3.65},
    {"step_name": "静置", "mode": "REST", "c_rate": 0.0,
     "duration_s": 1800, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
    {"step_name": "恒流放电（容量测试）", "mode": "CC_DISCHARGE", "c_rate": 0.20,
     "duration_s": 7200, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
    {"step_name": "静置", "mode": "REST", "c_rate": 0.0,
     "duration_s": 600, "voltage_min_v": 2.50, "voltage_max_v": 3.65},
]

TEMPLATE_SPECS = [
    {
        "template_code": "TPL-LFP-280A-FORMATION",
        "template_name": "LFP-280Ah 化成工艺模板",
        "process_type": "FORMATION",
        "base_steps": BASE_FORMATION_STEPS,
        "versions": [1, 2, 3]
    },
    {
        "template_code": "TPL-LFP-280A-GRADING",
        "template_name": "LFP-280Ah 分容工艺模板",
        "process_type": "GRADING",
        "base_steps": BASE_GRADING_STEPS,
        "versions": [1, 2, 3]
    }
]

STEP_FIELDS = (
    "step_no",
    "step_name",
    "mode",
    "current_a",
    "voltage_min_v",
    "voltage_max_v",
    "duration_s",
    "temperature_min_c",
    "temperature_max_c",
    "sampling_interval_ms"
)


# ----------------------------------------------------------------------
# 模板构造
# ----------------------------------------------------------------------
def _round_to(value: float, step: float) -> float:
    return round(round(value / step) * step, 3)


def _build_steps(
    base_steps: List[Dict[str, Any]],
    profile: Dict[str, Any],
    rng: random.Random
) -> List[Dict[str, Any]]:
    steps = []

    for index, base in enumerate(base_steps, start=1):
        mode = base["mode"]
        current_scale = profile["current_scale"] * rng.uniform(0.98, 1.02)
        c_rate = base["c_rate"] * current_scale

        if mode == "REST":
            current_a = 0.0
        elif mode == "CC_DISCHARGE":
            current_a = -round(c_rate * NOMINAL_CAPACITY_AH, 1)
        else:
            current_a = round(c_rate * NOMINAL_CAPACITY_AH, 1)

        duration_s = _round_to(
            base["duration_s"]
            * profile["duration_scale"]
            * rng.uniform(0.95, 1.05),
            30
        )
        if duration_s <= 0:
            duration_s = 30.0

        temperature_max_c = round(
            profile["temperature_max_c"] + rng.uniform(-0.5, 0.5), 1
        )
        if temperature_max_c <= TEMP_MIN_C:
            temperature_max_c = TEMP_MIN_C + 5.0

        steps.append({
            "step_no": index,
            "step_name": base["step_name"],
            "mode": mode,
            "current_a": current_a,
            "voltage_min_v": base["voltage_min_v"],
            "voltage_max_v": base["voltage_max_v"],
            "duration_s": float(duration_s),
            "temperature_min_c": TEMP_MIN_C,
            "temperature_max_c": temperature_max_c,
            "sampling_interval_ms": profile["sampling_interval_ms"]
        })

    return steps


def build_template(
    spec: Dict[str, Any],
    version: int,
    seed: int
) -> Dict[str, Any]:
    profile = VERSION_PROFILES[version]

    # 每个 (工序, 版本) 使用独立种子：增删版本不会改变其它版本的内容
    rng = random.Random("%s:%s:%s" % (seed, spec["process_type"], version))
    steps = _build_steps(spec["base_steps"], profile, rng)

    return {
        "template_code": spec["template_code"],
        "template_name": "%s v%d（%s）" % (
            spec["template_name"], version, profile["label"]
        ),
        "model_id": MODEL_ID,
        "process_type": spec["process_type"],
        "version": version,
        "description": "%s 生成器版本 v%d。" % (DISCLAIMER, version),
        "sampling_interval_ms": profile["sampling_interval_ms"],
        "steps": steps,
        "is_active": version == max(spec["versions"]),
        "effective_from": None
    }


def build_templates(seed: int = DEFAULT_SEED) -> List[Dict[str, Any]]:
    """构造全部模板 payload，并立即用现有 Pydantic 模型校验。"""

    payloads = []
    for spec in TEMPLATE_SPECS:
        for version in spec["versions"]:
            payload = build_template(spec, version, seed)
            TemplateCreate.model_validate(payload)  # 生成即校验
            payloads.append(payload)
    return payloads


# ----------------------------------------------------------------------
# 幂等计划
# ----------------------------------------------------------------------
def _normalize_steps(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    normalized = []
    for step in steps:
        normalized.append({
            "step_no": int(step["step_no"]),
            "step_name": step["step_name"],
            "mode": step["mode"],
            "current_a": round(float(step["current_a"]), 1),
            "voltage_min_v": round(float(step["voltage_min_v"]), 2),
            "voltage_max_v": round(float(step["voltage_max_v"]), 2),
            "duration_s": round(float(step["duration_s"]), 1),
            "temperature_min_c": round(float(step["temperature_min_c"]), 1),
            "temperature_max_c": round(float(step["temperature_max_c"]), 1),
            "sampling_interval_ms": int(step["sampling_interval_ms"])
        })
    return normalized


def _content_fingerprint(
    sampling_interval_ms: int,
    steps: List[Dict[str, Any]]
) -> str:
    canonical = json.dumps(
        {
            "sampling_interval_ms": int(sampling_interval_ms),
            "steps": _normalize_steps(steps)
        },
        ensure_ascii=False,
        sort_keys=True
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _document_matches(payload: Dict[str, Any], document: Dict[str, Any]) -> bool:
    if document.get("model_id") != payload["model_id"]:
        return False
    return _content_fingerprint(
        payload["sampling_interval_ms"], payload["steps"]
    ) == _content_fingerprint(
        document.get("sampling_interval_ms", -1),
        document.get("steps", [])
    )


def plan_templates(
    seed: int = DEFAULT_SEED,
    collection=None
) -> Dict[str, Any]:
    """只读规划：判断每个版本是 create / skip / conflict / blocked。"""

    collection = collection or TemplateService.get_collection()
    payloads = build_templates(seed)

    template_codes = sorted({spec["template_code"] for spec in TEMPLATE_SPECS})
    existing_docs = list(
        collection.find({"template_code": {"$in": template_codes}})
    )

    docs_by_group: Dict[Tuple[str, str], Dict[int, Dict[str, Any]]] = {}
    for document in existing_docs:
        key = (document["template_code"], document["process_type"])
        docs_by_group.setdefault(key, {})[
            int(document["version"])
        ] = document

    actions = []
    groups = []
    summary = {"create": 0, "skip": 0, "conflict": 0, "blocked": 0}

    for spec in TEMPLATE_SPECS:
        key = (spec["template_code"], spec["process_type"])
        existing = docs_by_group.get(key, {})
        active_version = next(
            (
                int(document["version"])
                for document in existing.values()
                if document.get("is_active")
            ),
            None
        )

        conflicts = {}
        group_payloads = [
            p for p in payloads
            if p["template_code"] == spec["template_code"]
            and p["process_type"] == spec["process_type"]
        ]
        for payload in group_payloads:
            version = payload["version"]
            document = existing.get(version)
            if document is not None and not _document_matches(payload, document):
                conflicts[version] = (
                    "已存在同版本但内容不同，生成器不覆盖历史版本，需人工确认"
                )

        groups.append({
            "template_code": spec["template_code"],
            "process_type": spec["process_type"],
            "existing_versions": sorted(existing.keys()),
            "active_version": active_version,
            "conflicts": sorted(conflicts.keys())
        })

        block_group = bool(conflicts)

        for payload in group_payloads:
            version = payload["version"]
            document = existing.get(version)

            if version in conflicts:
                action = "conflict"
                reason = conflicts[version]
            elif document is not None:
                action = "skip"
                reason = "同版本内容一致，跳过"
            elif block_group:
                action = "blocked"
                reason = "同模板存在内容冲突的历史版本，整组暂停写入"
            else:
                action = "create"
                reason = "新版本"

            summary[action] += 1
            actions.append({
                "template_code": spec["template_code"],
                "process_type": spec["process_type"],
                "version": version,
                "action": action,
                "reason": reason,
                "payload": payload
            })

    return {
        "model_id": MODEL_ID,
        "seed": seed,
        "database": collection.database.name,
        "groups": groups,
        "actions": actions,
        "templates": payloads,
        "summary": summary
    }


def apply_plan(plan: Dict[str, Any]) -> Dict[str, Any]:
    """通过 TemplateService 写入需要创建的版本；不删除、不覆盖。"""

    results = []
    summary = {"created": 0, "skipped": 0, "conflict": 0, "blocked": 0,
               "error": 0}

    for action in plan["actions"]:
        if action["action"] != "create":
            summary["skipped" if action["action"] == "skip"
                    else action["action"]] += 1
            results.append({
                "template_code": action["template_code"],
                "process_type": action["process_type"],
                "version": action["version"],
                "action": action["action"],
                "reason": action["reason"]
            })
            continue

        try:
            created = TemplateService.create_template(action["payload"])
        except AppError as exc:
            summary["error"] += 1
            results.append({
                "template_code": action["template_code"],
                "process_type": action["process_type"],
                "version": action["version"],
                "action": "error",
                "reason": exc.msg
            })
            continue

        summary["created"] += 1
        results.append({
            "template_code": action["template_code"],
            "process_type": action["process_type"],
            "version": created["version"],
            "action": "created",
            "id": created["id"],
            "is_active": created["is_active"]
        })

    return {"summary": summary, "results": results}


def generate(seed: int = DEFAULT_SEED, apply: bool = False) -> Dict[str, Any]:
    """供脚本与测试调用的统一入口。"""

    plan = plan_templates(seed)
    if not apply:
        return {"applied": False, "plan": plan, "result": None}

    return {"applied": True, "plan": plan, "result": apply_plan(plan)}


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def _print_plan(plan: Dict[str, Any]) -> None:
    print("目标数据库：%s" % plan["database"])
    print("型号：%s    随机种子：%s" % (plan["model_id"], plan["seed"]))
    print("")

    for group in plan["groups"]:
        print("模板 %s (%s)" % (
            group["template_code"], group["process_type"]
        ))
        print("  已有版本：%s    当前启用：%s" % (
            group["existing_versions"] or "无", group["active_version"]
        ))

    print("")
    print("版本动作：")
    for action in plan["actions"]:
        print("  [%-8s] %s %s v%d  %s" % (
            action["action"],
            action["template_code"],
            action["process_type"],
            action["version"],
            action["reason"]
        ))

    print("")
    print("汇总：create=%d skip=%d conflict=%d blocked=%d" % (
        plan["summary"]["create"],
        plan["summary"]["skip"],
        plan["summary"]["conflict"],
        plan["summary"]["blocked"]
    ))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="生成 LFP-280Ah 化成/分容工艺模板模拟数据"
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="实际写入 MongoDB；缺省只做 dry-run"
    )
    parser.add_argument(
        "--seed", type=int, default=DEFAULT_SEED,
        help="随机种子，默认 %d" % DEFAULT_SEED
    )
    parser.add_argument(
        "--json", action="store_true",
        help="输出 JSON（不含完整 steps）"
    )
    args = parser.parse_args(argv)

    try:
        outcome = generate(seed=args.seed, apply=args.apply)
    except AppError as exc:
        print("生成失败：%s（code=%s）" % (exc.msg, exc.code))
        return 1

    plan = outcome["plan"]

    if args.json:
        actions = [
            {
                "template_code": item["template_code"],
                "process_type": item["process_type"],
                "version": item["version"],
                "action": item["action"],
                "reason": item["reason"]
            }
            for item in plan["actions"]
        ]
        print(json.dumps({
            "applied": outcome["applied"],
            "database": plan["database"],
            "seed": plan["seed"],
            "model_id": plan["model_id"],
            "summary": plan["summary"],
            "groups": plan["groups"],
            "actions": actions,
            "result": outcome["result"]
        }, ensure_ascii=False, indent=2))
    else:
        _print_plan(plan)

        if outcome["applied"]:
            result = outcome["result"]
            print("")
            print("写入结果：created=%d skipped=%d conflict=%d blocked=%d error=%d"
                  % (
                      result["summary"]["created"],
                      result["summary"]["skipped"],
                      result["summary"]["conflict"],
                      result["summary"]["blocked"],
                      result["summary"]["error"]
                  ))
            for item in result["results"]:
                if item["action"] in ("created", "error"):
                    print("  [%-7s] %s v%s %s" % (
                        item["action"],
                        item["template_code"],
                        item["version"],
                        item.get("id", item.get("reason", ""))
                    ))
        else:
            print("")
            print("dry-run：未写入 MongoDB。确认无误后加 --apply。")

    has_problem = (
        plan["summary"]["conflict"] > 0
        or (outcome["result"] or {}).get("summary", {}).get("error", 0) > 0
    )
    return 1 if has_problem else 0


if __name__ == "__main__":
    sys.exit(main())
