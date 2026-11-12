"""电芯工步曲线模拟数据生成器（B 第三阶段）。

输入：A 导出的“电芯 + 绑定”身份文件 CSV / JSON / JSONL，字段见
docs/B_API契约.md 第 9 节。生成器不会自行编造 cell_code 或 bind_id，
没有身份文件时不会向业务库写入任何曲线。

行为：
- 默认 dry-run：只统计、抽样预览并做 Schema 校验，不写 MongoDB；
- --apply 才通过 CurveService.bulk_upsert 写入（幂等，已存在则跳过）；
- 采样点由固定种子决定，重复执行生成完全相同的数据；
- 不清空、不删除任何已存在的曲线。

用法（项目根目录）：
    .venv/Scripts/python.exe scripts/generate_curves.py --identities identities.json
    .venv/Scripts/python.exe scripts/generate_curves.py --identities identities.csv --apply
    .venv/Scripts/python.exe scripts/generate_curves.py --identities identities.jsonl --limit 20 --preview 3
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

PROJECT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_DIR / "backend"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from dotenv import load_dotenv  # noqa: E402
from pydantic import ValidationError  # noqa: E402

load_dotenv(BACKEND_DIR / ".env")

from app.db.mongodb import mongodb  # noqa: E402
from app.schemas.curve import CurveCreate  # noqa: E402
from app.services.batch_ref_service import BatchReferenceService  # noqa: E402
from app.services.curve_service import CurveService  # noqa: E402
from app.services.template_service import TemplateService  # noqa: E402
from scripts import curve_data  # noqa: E402

DEFAULT_SEED = 20261110
DEFAULT_MAX_DOCS = 2000
DEFAULT_MAX_POINTS = 2_000_000
BATCH_DOC_LIMIT = 50
BATCH_POINT_LIMIT = 100_000
EXISTING_QUERY_CHUNK = 200


# ----------------------------------------------------------------------
# 模板与已存在文档
# ----------------------------------------------------------------------
def load_templates(
    identities: List[Dict[str, Any]]
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """为每个 (model_id, process_type) 取当前启用模板。"""

    templates: Dict[Tuple[str, str], Dict[str, Any]] = {}
    missing: List[Dict[str, str]] = []

    for identity in identities:
        key = (identity["model_id"], identity["process_type"])
        if key in templates:
            continue
        if any(item["model_id"] == key[0]
               and item["process_type"] == key[1] for item in missing):
            continue

        template = TemplateService.get_active(
            model_id=key[0], process_type=key[1]
        )
        if template is None:
            missing.append({
                "model_id": key[0],
                "process_type": key[1]
            })
            continue
        templates[key] = template

    if missing:
        raise curve_data.CurveDataError(
            "缺少启用工艺模板，无法生成曲线：%s。请先运行 "
            "scripts/generate_templates.py --apply，或由 A/B 确认模板。"
            % "; ".join(
                "%s/%s" % (item["model_id"], item["process_type"])
                for item in missing
            ),
            details=missing
        )

    return templates


def _chunks(items: List[Any], size: int) -> Iterator[List[Any]]:
    for start in range(0, len(items), size):
        yield items[start:start + size]


def existing_business_keys(
    identities: List[Dict[str, Any]]
) -> set:
    """查询已存在的业务键集合，避免重复生成采样点。"""

    collection = CurveService.get_collection()
    keys = set()

    for chunk in _chunks(identities, EXISTING_QUERY_CHUNK):
        query = {
            "$or": [
                {
                    "cell_code": item["cell_code"],
                    "bind_id": item["bind_id"],
                    "process_type": item["process_type"]
                }
                for item in chunk
            ]
        }
        projection = {
            "_id": 0,
            "cell_code": 1,
            "process_type": 1,
            "step_no": 1,
            "bind_id": 1
        }
        for document in collection.find(query, projection):
            keys.add((
                document.get("cell_code"),
                document.get("process_type"),
                int(document.get("step_no") or 0),
                int(document.get("bind_id") or 0)
            ))

    return keys


# ----------------------------------------------------------------------
# 计划与执行
# ----------------------------------------------------------------------
def _template_steps(template: Dict[str, Any]) -> List[Dict[str, Any]]:
    steps = sorted(
        template.get("steps") or [],
        key=lambda item: int(item["step_no"])
    )
    if not steps:
        raise curve_data.CurveDataError(
            "模板 %s v%s 没有工步"
            % (template.get("template_code"), template.get("version"))
        )
    return steps


def _step_interval(
    step: Dict[str, Any],
    template: Dict[str, Any]
) -> int:
    return int(
        step.get("sampling_interval_ms")
        or template.get("sampling_interval_ms")
        or 5000
    )


def build_plan(
    identities: List[Dict[str, Any]],
    seed: int = DEFAULT_SEED,
    max_docs: int = DEFAULT_MAX_DOCS,
    max_points: int = DEFAULT_MAX_POINTS,
    allow_large: bool = False
) -> Dict[str, Any]:
    """只读规划：统计要生成哪些文档、预计采样点数。"""

    templates = load_templates(identities)
    existing_keys = existing_business_keys(identities)

    docs_to_create = 0
    points_estimate = 0
    existing_docs_skipped = 0
    docs_by_process: Dict[str, int] = {}
    points_by_process: Dict[str, int] = {}

    for identity in identities:
        template = templates[(identity["model_id"], identity["process_type"])]
        process_type = identity["process_type"]

        for step in _template_steps(template):
            key = (
                identity["cell_code"],
                process_type,
                int(step["step_no"]),
                identity["bind_id"]
            )
            if key in existing_keys:
                existing_docs_skipped += 1
                continue

            duration_s = curve_data.step_duration(step)
            point_count = curve_data.estimate_point_count(
                duration_s, _step_interval(step, template)
            )

            docs_to_create += 1
            points_estimate += point_count
            docs_by_process[process_type] = (
                docs_by_process.get(process_type, 0) + 1
            )
            points_by_process[process_type] = (
                points_by_process.get(process_type, 0) + point_count
            )

    if not allow_large:
        if max_docs > 0 and docs_to_create > max_docs:
            raise curve_data.CurveDataError(
                "本次将生成 %d 个曲线文档，超过上限 %d。请用 --limit 缩小身份"
                "数量，或显式提高 --max-docs。" % (docs_to_create, max_docs),
                details={
                    "docs_to_create": docs_to_create,
                    "max_docs": max_docs
                }
            )
        if max_points > 0 and points_estimate > max_points:
            raise curve_data.CurveDataError(
                "预计生成 %d 个采样点，超过上限 %d。请用 --limit 缩小规模，"
                "或显式提高 --max-points。" % (points_estimate, max_points),
                details={
                    "points_estimate": points_estimate,
                    "max_points": max_points
                }
            )

    return {
        "seed": seed,
        "database": mongodb.get_database().name,
        "identities": identities,
        "templates": templates,
        "existing_keys": existing_keys,
        "summary": {
            "identities": len(identities),
            "templates": [
                {
                    "model_id": key[0],
                    "process_type": key[1],
                    "template_code": template.get("template_code"),
                    "version": template.get("version")
                }
                for key, template in sorted(templates.items())
            ],
            "existing_docs_skipped": existing_docs_skipped,
            "docs_to_create": docs_to_create,
            "estimated_points": points_estimate,
            "docs_by_process": docs_by_process,
            "points_by_process": points_by_process
        }
    }


def _doc_key(document: Dict[str, Any]) -> Tuple[str, str, int, int]:
    return (
        document["cell_code"],
        document["process_type"],
        int(document["step_no"]),
        int(document["bind_id"])
    )


def _register_written_documents(
    chunk: List[Dict[str, Any]],
    result: Dict[str, Any],
    summary: Dict[str, Any]
) -> None:
    """对 bulk_upsert 成功写入的文档批量登记引用。"""

    documents = []
    for item in result.get("items", []):
        index = item.get("index")
        if item.get("action") not in ("created", "updated", "skipped"):
            continue
        if not item.get("mongo_doc_id"):
            continue
        if index is None or index >= len(chunk):
            continue
        raw = chunk[index]
        documents.append({
            "mongo_doc_id": item["mongo_doc_id"],
            "cell_code": raw.get("cell_code"),
            "batch_no": raw.get("batch_no"),
            "bind_id": raw.get("bind_id"),
            "process_type": raw.get("process_type"),
            "step_no": raw.get("step_no"),
            "step_name": raw.get("step_name")
        })

    if not documents:
        return

    try:
        registration = BatchReferenceService().register_documents(documents)
    except Exception as exc:  # 不因登记异常丢失 MongoDB 已写数据
        summary["reference_errors"] += len(documents)
        summary["errors"].append({
            "batch": "reference_registration",
            "error": getattr(exc, "msg", str(exc))
        })
        return

    summary["registered"] += registration["registered"]
    summary["queued"] += registration["queued"]
    summary["reference_errors"] += registration["errors"]
    for item in registration.get("items", []):
        if item.get("status") == "error":
            summary["errors"].append({
                "batch": "reference_registration",
                "index": item.get("index"),
                "mongo_doc_id": item.get("mongo_doc_id"),
                "error_code": item.get("error_code"),
                "error": item.get("error")
            })


def _register_existing_documents(
    plan: Dict[str, Any],
    summary: Dict[str, Any]
) -> None:
    """对计划中已存在（skipped）的文档补登记引用，用于补偿历史漏登记。"""

    keys = list(plan.get("existing_keys") or [])
    if not keys:
        return

    collection = CurveService.get_collection()
    projection = {
        "_id": 1, "cell_code": 1, "batch_no": 1, "bind_id": 1,
        "process_type": 1, "step_no": 1, "step_name": 1
    }

    for start in range(0, len(keys), EXISTING_QUERY_CHUNK):
        chunk = keys[start:start + EXISTING_QUERY_CHUNK]
        query = {
            "$or": [
                {
                    "cell_code": key[0],
                    "process_type": key[1],
                    "step_no": key[2],
                    "bind_id": key[3]
                }
                for key in chunk
            ]
        }
        documents = []
        for document in collection.find(query, projection):
            documents.append({
                "mongo_doc_id": str(document["_id"]),
                "cell_code": document.get("cell_code"),
                "batch_no": document.get("batch_no"),
                "bind_id": document.get("bind_id"),
                "process_type": document.get("process_type"),
                "step_no": document.get("step_no"),
                "step_name": document.get("step_name")
            })

        if not documents:
            continue

        try:
            registration = BatchReferenceService().register_documents(documents)
        except Exception as exc:
            summary["reference_errors"] += len(documents)
            summary["errors"].append({
                "batch": "existing_reference_registration",
                "error": getattr(exc, "msg", str(exc))
            })
            continue

        summary["registered"] += registration["registered"]
        summary["queued"] += registration["queued"]
        summary["reference_errors"] += registration["errors"]
        for item in registration.get("items", []):
            if item.get("status") == "error":
                summary["errors"].append({
                    "batch": "existing_reference_registration",
                    "index": item.get("index"),
                    "mongo_doc_id": item.get("mongo_doc_id"),
                    "error_code": item.get("error_code"),
                    "error": item.get("error")
                })


def _flush_chunk(
    chunk: List[Dict[str, Any]],
    summary: Dict[str, Any],
    register_refs: bool
) -> None:
    if not chunk:
        return

    result = CurveService.bulk_upsert(chunk, overwrite=False)
    summary["created"] += result["created"]
    summary["updated"] += result["updated"]
    summary["skipped"] += result["skipped"]
    summary["invalid"] += result["invalid"]
    summary["errors"].extend(result["errors"])
    if register_refs:
        _register_written_documents(chunk, result, summary)
    chunk.clear()


def apply_plan(
    plan: Dict[str, Any],
    register_refs: bool = True
) -> Dict[str, Any]:
    """按计划生成并写入；已存在的业务键跳过，不覆盖。

    register_refs=True 时对 created/updated/skipped 的有效文档批量登记引用；
    invalid/error 不登记；登记异常不删除 MongoDB 文档。
    """

    summary: Dict[str, Any] = {
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "invalid": 0,
        "registered": 0,
        "queued": 0,
        "reference_errors": 0,
        "errors": []
    }

    chunk: List[Dict[str, Any]] = []
    chunk_points = 0

    for identity in plan["identities"]:
        template = plan["templates"][
            (identity["model_id"], identity["process_type"])
        ]

        for document in curve_data.iter_identity_documents(
            identity, template, plan["seed"]
        ):
            if _doc_key(document) in plan["existing_keys"]:
                continue

            try:
                CurveCreate.model_validate(document)
            except ValidationError as exc:
                summary["invalid"] += 1
                summary["errors"].append({
                    "cell_code": identity["cell_code"],
                    "process_type": identity["process_type"],
                    "step_no": document["step_no"],
                    "error": "; ".join(
                        "%s: %s" % (
                            ".".join(str(part) for part in err.get("loc", [])),
                            err.get("msg", "")
                        )
                        for err in exc.errors()[:3]
                    )
                })
                continue

            chunk.append(document)
            chunk_points += len(document["points"])

            if (len(chunk) >= BATCH_DOC_LIMIT
                    or chunk_points >= BATCH_POINT_LIMIT):
                _flush_chunk(chunk, summary, register_refs)
                chunk_points = 0

    _flush_chunk(chunk, summary, register_refs)
    if register_refs:
        _register_existing_documents(plan, summary)
    summary["remaining"] = max(
        plan["summary"]["docs_to_create"] - summary["created"]
        - summary["skipped"] - summary["invalid"],
        0
    )
    return summary


def preview_documents(
    plan: Dict[str, Any],
    limit: int = 3
) -> List[Dict[str, Any]]:
    """生成少量文档用于 dry-run 预览（完整采样点不打印）。"""

    previews: List[Dict[str, Any]] = []
    limit = max(1, min(int(limit), 20))

    for identity in plan["identities"]:
        template = plan["templates"][
            (identity["model_id"], identity["process_type"])
        ]
        for document in curve_data.iter_identity_documents(
            identity, template, plan["seed"]
        ):
            if _doc_key(document) in plan["existing_keys"]:
                continue

            CurveCreate.model_validate(document)
            first = document["points"][0]
            last = document["points"][-1]
            previews.append({
                "cell_code": document["cell_code"],
                "batch_no": document["batch_no"],
                "bind_id": document["bind_id"],
                "process_type": document["process_type"],
                "step_no": document["step_no"],
                "step_name": document["step_name"],
                "point_count": len(document["points"]),
                "sampling_interval_ms": document["sampling_interval_ms"],
                "duration_s": round(
                    last["elapsed_s"] - first["elapsed_s"], 3
                ),
                "first_point": first,
                "last_point": last
            })
            if len(previews) >= limit:
                return previews

    return previews


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def _print_summary(plan: Dict[str, Any], report: Dict[str, Any]) -> None:
    summary = plan["summary"]
    print("目标数据库：%s" % plan["database"])
    print("随机种子：%s" % plan["seed"])
    print("身份文件：读取 %d 行，有效 %d 条，重复 %d，过滤 %d，截断 %d"
          % (
              report["rows"], report["loaded"], report["duplicates"],
              report["filtered"], report["limited"]
          ))
    print("")
    print("使用模板：")
    for item in summary["templates"]:
        print("  %s / %s -> %s v%s" % (
            item["model_id"], item["process_type"],
            item["template_code"], item["version"]
        ))
    print("")
    print("已存在文档跳过：%d" % summary["existing_docs_skipped"])
    print("待生成文档：%d    预计采样点：%d" % (
        summary["docs_to_create"], summary["estimated_points"]
    ))
    for process_type in sorted(summary["docs_by_process"]):
        print("  %s: %d 个文档 / %d 个采样点" % (
            process_type,
            summary["docs_by_process"][process_type],
            summary["points_by_process"][process_type]
        ))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="根据 A 导出的电芯/绑定身份生成曲线采样数据"
    )
    parser.add_argument(
        "--identities", required=True,
        help="身份文件：CSV / JSON / JSONL，或 - 表示标准输入"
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
        "--limit", type=int, default=0,
        help="最多处理多少条身份（0 表示不限制）"
    )
    parser.add_argument(
        "--model-id", default=None,
        help="身份文件缺少 model_id 时使用的默认型号"
    )
    parser.add_argument(
        "--process-type", default=None,
        choices=curve_data.PROCESS_TYPES,
        help="只生成指定工序"
    )
    parser.add_argument(
        "--max-docs", type=int, default=DEFAULT_MAX_DOCS,
        help="单次最多生成文档数，默认 %d" % DEFAULT_MAX_DOCS
    )
    parser.add_argument(
        "--max-points", type=int, default=DEFAULT_MAX_POINTS,
        help="单次最多生成采样点数，默认 %d" % DEFAULT_MAX_POINTS
    )
    parser.add_argument(
        "--allow-large", action="store_true",
        help="跳过文档数/采样点数上限检查（慎用）"
    )
    parser.add_argument(
        "--preview", type=int, default=3,
        help="dry-run 时预览的文档数，默认 3"
    )
    parser.add_argument(
        "--skip-ref-registration", action="store_true",
        help="只写 MongoDB，不自动登记 Vastbase 引用"
    )
    parser.add_argument(
        "--json", action="store_true",
        help="输出机器可读 JSON"
    )
    args = parser.parse_args(argv)

    try:
        loaded = curve_data.load_identities(
            path=args.identities,
            model_id=args.model_id,
            process_type=args.process_type,
            limit=args.limit or None
        )
        if not loaded["identities"]:
            raise curve_data.CurveDataError(
                "身份文件没有有效记录，未生成任何曲线"
            )

        plan = build_plan(
            identities=loaded["identities"],
            seed=args.seed,
            max_docs=args.max_docs,
            max_points=args.max_points,
            allow_large=args.allow_large
        )

        result = None
        previews: List[Dict[str, Any]] = []
        if args.apply:
            result = apply_plan(
                plan, register_refs=not args.skip_ref_registration
            )
        elif args.preview > 0:
            previews = preview_documents(plan, args.preview)

    except curve_data.CurveDataError as exc:
        payload = {"code": 4001, "msg": str(exc)}
        if exc.details is not None:
            payload["details"] = exc.details
        print(json.dumps(payload, ensure_ascii=False, indent=2)
              if args.json else "生成失败：%s" % exc)
        return 1

    if args.json:
        print(json.dumps({
            "applied": bool(args.apply),
            "database": plan["database"],
            "seed": plan["seed"],
            "report": loaded["report"],
            "summary": plan["summary"],
            "preview": previews,
            "result": result
        }, ensure_ascii=False, indent=2))
    else:
        _print_summary(plan, loaded["report"])

        if previews:
            print("")
            print("dry-run 预览（采样点不展开）：")
            for item in previews:
                print("  %s %s v%s p=%d %sms %ss" % (
                    item["cell_code"], item["process_type"], item["step_no"],
                    item["point_count"], item["sampling_interval_ms"],
                    item["duration_s"]
                ))

        if result is not None:
            print("")
            print(
                "写入结果：created=%d skipped=%d invalid=%d "
                "registered=%d queued=%d reference_errors=%d errors=%d"
                % (
                    result["created"], result["skipped"],
                    result["invalid"], result["registered"],
                    result["queued"], result["reference_errors"],
                    len(result["errors"])
                )
            )
            for error in result["errors"][:5]:
                print("  [error] %s" % json.dumps(error, ensure_ascii=False))
        else:
            print("")
            print("dry-run：未写入 MongoDB。确认身份与数量后加 --apply。")

    has_problem = bool(
        result is not None and (result["invalid"] > 0 or result["errors"])
    )
    return 1 if has_problem else 0


if __name__ == "__main__":
    sys.exit(main())
