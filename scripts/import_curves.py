"""曲线文件批量导入（B 第三阶段）。

用于把外部生成/交换的曲线 JSON、JSONL 导入 MongoDB：
- 默认 dry-run，只校验不写入；
- --apply 才通过 CurveService.bulk_upsert 幂等写入；
- 默认遇到任何非法文档就整体不写入，--skip-invalid 可只导入合法部分；
- 不清空集合、不删除已有文档；--overwrite 才覆盖同业务键的 points。

用法：
    .venv/Scripts/python.exe scripts/import_curves.py --input curves.jsonl
    .venv/Scripts/python.exe scripts/import_curves.py --input curves.jsonl --apply
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_DIR / "backend"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND_DIR / ".env")

from app.db.mongodb import mongodb  # noqa: E402
from app.services.batch_ref_service import BatchReferenceService  # noqa: E402
from app.services.curve_service import CurveService  # noqa: E402
from scripts import curve_data  # noqa: E402

BATCH_DOC_LIMIT = 50
BATCH_POINT_LIMIT = 100_000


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
    except Exception as exc:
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


def _flush_chunk(
    chunk: List[Dict[str, Any]],
    summary: Dict[str, Any],
    overwrite: bool,
    register_refs: bool
) -> None:
    if not chunk:
        return

    result = CurveService.bulk_upsert(chunk, overwrite=overwrite)
    summary["created"] += result["created"]
    summary["updated"] += result["updated"]
    summary["skipped"] += result["skipped"]
    summary["invalid"] += result["invalid"]
    summary["errors"].extend(result["errors"])
    if register_refs:
        _register_written_documents(chunk, result, summary)
    chunk.clear()


def import_documents(
    documents: List[Dict[str, Any]],
    overwrite: bool = False,
    register_refs: bool = True
) -> Dict[str, Any]:
    """分批幂等导入，返回汇总；register_refs=True 时自动登记引用。"""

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

    for document in documents:
        chunk.append(document)
        chunk_points += len(document.get("points") or [])

        if (len(chunk) >= BATCH_DOC_LIMIT
                or chunk_points >= BATCH_POINT_LIMIT):
            _flush_chunk(chunk, summary, overwrite, register_refs)
            chunk_points = 0

    _flush_chunk(chunk, summary, overwrite, register_refs)
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="把曲线 JSON/JSONL 文件幂等导入 MongoDB"
    )
    parser.add_argument("--input", required=True, help="曲线文件，- 表示标准输入")
    parser.add_argument(
        "--apply", action="store_true",
        help="实际写入；缺省只做 dry-run"
    )
    parser.add_argument(
        "--overwrite", action="store_true",
        help="同业务键已存在时用文件内容覆盖（默认跳过）"
    )
    parser.add_argument(
        "--skip-invalid", action="store_true",
        help="存在非法文档时仍导入合法部分（默认整体不写）"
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
        loaded = curve_data.load_curve_file(args.input)
    except curve_data.CurveDataError as exc:
        print(json.dumps({"code": 4001, "msg": str(exc)},
                         ensure_ascii=False)
              if args.json else "导入失败：%s" % exc)
        return 1

    documents = loaded["documents"]
    errors = loaded["errors"]

    if errors and args.apply and not args.skip_invalid:
        payload = {
            "code": 4001,
            "msg": "文件中有 %d 条非法曲线，未写入任何数据；"
                   "修正后重试或加 --skip-invalid" % len(errors),
            "errors": errors[:20]
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2)
              if args.json else payload["msg"])
        return 1

    result = None
    if args.apply and documents:
        result = import_documents(
            documents,
            overwrite=args.overwrite,
            register_refs=not args.skip_ref_registration
        )

    if args.json:
        print(json.dumps({
            "applied": bool(args.apply),
            "database": mongodb.get_database().name,
            "valid_documents": len(documents),
            "invalid_documents": len(errors),
            "errors": errors[:50],
            "result": result
        }, ensure_ascii=False, indent=2))
    else:
        print("目标数据库：%s" % mongodb.get_database().name)
        print("合法文档：%d    非法文档：%d" % (len(documents), len(errors)))
        for error in errors[:5]:
            print("  [invalid] #%s %s" % (error.get("index"), error.get("error")))

        if result is not None:
            print(
                "写入结果：created=%d updated=%d skipped=%d invalid=%d "
                "registered=%d queued=%d reference_errors=%d"
                % (
                    result["created"], result["updated"],
                    result["skipped"], result["invalid"],
                    result["registered"], result["queued"],
                    result["reference_errors"]
                )
            )
        else:
            print("dry-run：未写入 MongoDB。确认后加 --apply。")

    has_problem = bool(errors and not args.skip_invalid)
    if result is not None and result.get("reference_errors", 0) > 0:
        has_problem = True
    return 1 if has_problem else 0


if __name__ == "__main__":
    sys.exit(main())
