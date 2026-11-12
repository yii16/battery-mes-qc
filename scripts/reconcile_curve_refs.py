"""双库一致性检查与补偿（reconcile）。

默认只读；只有显式 --apply 才通过 BatchReferenceService 补齐 missing_refs。
不会删除/覆盖已有引用；dangling_refs 与 key_mismatch 只报告，不自动修复。

用法：
    .venv/Scripts/python.exe scripts/reconcile_curve_refs.py --batch-no BATCH-001
    .venv/Scripts/python.exe scripts/reconcile_curve_refs.py --cell-code FC-... --json
    .venv/Scripts/python.exe scripts/reconcile_curve_refs.py --batch-no BATCH-001 --apply
"""

import argparse
import json
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_DIR / "backend"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(BACKEND_DIR / ".env")

from app.core.errors import AppError  # noqa: E402
from app.db.vastbase import vastbase  # noqa: E402
from app.services.batch_ref_service import BatchReferenceService  # noqa: E402


def _print_report(report, applied):
    before = report["before"]
    after = report["after"]

    print("范围：batch_no=%s cell_code=%s limit=%s"
          % (
              before["scope"]["batch_no"],
              before["scope"]["cell_code"],
              before["scope"]["limit"]
          ))
    print("检查文档：%d" % before["checked"])
    print("修复前：missing=%d dangling=%d key_mismatch=%d"
          % (
              before["counts"]["missing_refs"],
              before["counts"]["dangling_refs"],
              before["counts"]["key_mismatch"]
          ))
    print("Outbox：pending=%d failed=%d done=%d"
          % (
              before["outbox"]["pending"],
              before["outbox"]["failed"],
              before["outbox"]["done"]
          ))

    for item in before["missing_refs"][:20]:
        print("  [missing] %s %s %s v%s bind=%s" % (
            item["mongo_doc_id"], item.get("cell_code"),
            item.get("process_type"), item.get("step_no"),
            item.get("bind_id")
        ))
    for item in before["dangling_refs"][:20]:
        print("  [dangling] ref=%s doc=%s bind=%s %s v%s" % (
            item["curve_ref_id"], item["mongo_doc_id"],
            item["bind_id"], item["process_type"], item["step_no"]
        ))
    for item in before["key_mismatch"][:20]:
        print("  [mismatch] doc=%s mongo=%s vastbase=%s" % (
            item["mongo_doc_id"], item["mongo"], item["vastbase"]
        ))

    if applied and report.get("registration"):
        registration = report["registration"]
        print("修复结果：registered=%d queued=%d errors=%d"
              % (
                  registration["registered"],
                  registration["queued"],
                  registration["errors"]
              ))
        for item in registration.get("items", [])[:20]:
            print("  [%s] %s %s" % (
                item["status"], item["mongo_doc_id"],
                item.get("error") or item.get("curve_ref_id") or ""
            ))
        print("修复后：missing=%d dangling=%d key_mismatch=%d"
              % (
                  after["counts"]["missing_refs"],
                  after["counts"]["dangling_refs"],
                  after["counts"]["key_mismatch"]
              ))
        print("Outbox：pending=%d failed=%d done=%d"
              % (
                  after["outbox"]["pending"],
                  after["outbox"]["failed"],
                  after["outbox"]["done"]
              ))
    elif not applied:
        print("dry-run：未执行补偿；确认后加 --apply。")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="检查 MongoDB 曲线与 Vastbase 引用一致性，并在 --apply 时补齐 missing_refs"
    )
    parser.add_argument("--batch-no", default=None, help="限定生产批次")
    parser.add_argument("--cell-code", default=None, help="限定电芯条码")
    parser.add_argument(
        "--limit", type=int, default=1000,
        help="最多检查多少条 MongoDB 文档，默认 1000"
    )
    parser.add_argument(
        "--json", action="store_true", help="输出机器可读 JSON"
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="实际补齐 missing_refs；默认只读"
    )
    args = parser.parse_args(argv)

    if not vastbase.is_configured():
        print("Vastbase 未配置，无法执行 reconcile")
        return 1

    try:
        report = BatchReferenceService().reconcile(
            batch_no=args.batch_no,
            cell_code=args.cell_code,
            limit=args.limit,
            apply=args.apply
        )
    except (AppError, Exception) as exc:
        message = getattr(exc, "msg", str(exc))
        if args.json:
            print(json.dumps(
                {"code": 5000, "msg": "reconcile 失败：%s" % message},
                ensure_ascii=False, indent=2
            ))
        else:
            print("reconcile 失败：%s" % message)
        return 1

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    else:
        _print_report(report, args.apply)

    after = report["after"]["counts"]
    unresolved = (
        after["missing_refs"] + after["dangling_refs"] + after["key_mismatch"]
    )
    if unresolved:
        return 1
    if args.apply and report.get("registration", {}).get("queued", 0) > 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
