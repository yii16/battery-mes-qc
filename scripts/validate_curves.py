"""MongoDB 曲线数据只读校验（B 第三阶段）。

检查内容：
- 文档是否符合 CurveCreate 契约（字段、单位、采样点单调性）；
- point_count / duration_s 与 points 是否一致；
- created_at、is_archived 等元数据；
- 扫描范围内业务键是否重复。

不访问 Vastbase，不修改任何数据。双库引用一致性请使用
`GET /api/curve-refs/integrity/{cell_code}`（需要 A 的 Vastbase）。

用法：
    .venv/Scripts/python.exe scripts/validate_curves.py
    .venv/Scripts/python.exe scripts/validate_curves.py --batch-no BATCH-001 --limit 5000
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
from app.services.curve_service import CurveService  # noqa: E402
from scripts import curve_data  # noqa: E402


def validate_collection(
    cell_code: Optional[str] = None,
    batch_no: Optional[str] = None,
    process_type: Optional[str] = None,
    include_archived: bool = False,
    limit: int = 1000
) -> Dict[str, Any]:
    query: Dict[str, Any] = {}
    if cell_code:
        query["cell_code"] = cell_code
    if batch_no:
        query["batch_no"] = batch_no
    if process_type:
        query["process_type"] = process_type
    if not include_archived:
        query["is_archived"] = {"$ne": True}

    collection = CurveService.get_collection()
    cursor = collection.find(query).sort([("_id", 1)]).limit(limit)

    issues: List[Dict[str, Any]] = []
    duplicates: List[Dict[str, Any]] = []
    seen: Dict[Any, str] = {}
    checked = 0

    for document in cursor:
        checked += 1
        doc_id = str(document.get("_id"))
        problems = curve_data.validate_document(document)

        key = (
            document.get("cell_code"),
            document.get("process_type"),
            document.get("step_no"),
            document.get("bind_id")
        )
        if key in seen:
            duplicates.append({
                "id": doc_id,
                "duplicate_of": seen[key],
                "key": list(key)
            })
            problems.append("业务键与文档 %s 重复" % seen[key])
        else:
            seen[key] = doc_id

        if problems:
            issues.append({
                "id": doc_id,
                "cell_code": document.get("cell_code"),
                "process_type": document.get("process_type"),
                "step_no": document.get("step_no"),
                "bind_id": document.get("bind_id"),
                "problems": problems
            })

    return {
        "database": mongodb.get_database().name,
        "query": {
            "cell_code": cell_code,
            "batch_no": batch_no,
            "process_type": process_type,
            "include_archived": include_archived,
            "limit": limit
        },
        "checked": checked,
        "invalid": len(issues),
        "duplicates": len(duplicates),
        "issues": issues,
        "duplicate_details": duplicates
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="只读校验 MongoDB 中的曲线文档"
    )
    parser.add_argument("--cell-code", default=None)
    parser.add_argument("--batch-no", default=None)
    parser.add_argument(
        "--process-type", default=None,
        choices=curve_data.PROCESS_TYPES
    )
    parser.add_argument(
        "--include-archived", action="store_true",
        help="同时校验已归档文档"
    )
    parser.add_argument(
        "--limit", type=int, default=1000,
        help="最多校验多少条，默认 1000"
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    limit = max(1, min(int(args.limit), 20000))
    result = validate_collection(
        cell_code=args.cell_code,
        batch_no=args.batch_no,
        process_type=args.process_type,
        include_archived=args.include_archived,
        limit=limit
    )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("目标数据库：%s" % result["database"])
        print("已校验：%d    异常：%d    重复业务键：%d"
              % (result["checked"], result["invalid"], result["duplicates"]))
        for issue in result["issues"][:20]:
            print("  [invalid] %s %s v%s bind=%s" % (
                issue["id"], issue["cell_code"],
                issue["step_no"], issue["bind_id"]
            ))
            for problem in issue["problems"]:
                print("      - %s" % problem)

    return 1 if (result["invalid"] or result["duplicates"]) else 0


if __name__ == "__main__":
    sys.exit(main())
