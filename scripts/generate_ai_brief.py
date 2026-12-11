"""在命令行生成 AI 质量简报（不经过前端，便于自测模型效果）。

与 POST /api/ai/quality-report 走同一个服务，区别只有两点：
- 不做身份与角色判断（留痕的 requested_by 记为 SYSTEM）；
- 不受每分钟限流约束。

用法（项目根目录）：
    python scripts/generate_ai_brief.py                                   # 全局范围
    python scripts/generate_ai_brief.py --scope batch --batch-no BATCH-DEMO-001
    python scripts/generate_ai_brief.py --no-suggestions                  # 不要求操作建议
    python scripts/generate_ai_brief.py --strict                          # 模型不可用直接报错，不降级
    python scripts/generate_ai_brief.py --json                            # 输出完整 JSON

退出码：0 = 已生成（OK 或 FALLBACK）；2 = 范围内没有数据（NO_DATA）；1 = 失败。
简报会写入 MongoDB 的 ai_briefings；输出中不包含模型原始文本、输入上下文与密钥，
需要复盘时查 ai_briefings（llm.raw_output / input_context 字段）。
"""

import argparse
import json
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_DIR / "backend"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.ai import llm_client  # noqa: E402
from app.core.errors import AppError  # noqa: E402
from app.db.mongodb import mongodb  # noqa: E402
from app.services.ai_brief_service import QualityBriefService  # noqa: E402


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="生成 AI 质量简报（批次或全局范围）")
    parser.add_argument(
        "--scope", choices=("global", "batch"), default="global",
        help="范围：global=全库最终检测聚合；batch=指定批次（默认 global）"
    )
    parser.add_argument(
        "--batch-no", default=None,
        help="scope=batch 时必填，例如 BATCH-DEMO-001"
    )
    parser.add_argument(
        "--no-suggestions", action="store_true",
        help="不要求操作建议（narrative.actions 为空数组）"
    )
    parser.add_argument(
        "--strict", action="store_true",
        help="严格模式：模型不可用或输出不合格时直接报错，不降级为规则版"
    )
    parser.add_argument(
        "--json", action="store_true", help="输出完整的简报 JSON"
    )
    return parser.parse_args(argv)


def print_brief(brief):
    narrative = brief["narrative"]
    print("=" * 72)
    print("简报编号：%s" % brief["brief_id"])
    scope = brief["scope"]
    print("范围：%s" % ("批次 %s" % scope["batch_no"] if scope["batch_no"] else "全局"))
    kpi = brief["kpi"]
    grades = kpi["grade_distribution"]
    print("最终检测 %d 颗：A %d / B %d / C %d / REJECT %d；合格率 %s%%，不良率 %s%%"
          % (kpi["inspected_count"], grades["A"], grades["B"], grades["C"],
             grades["REJECT"], kpi["qualified_rate_pct"], kpi["defect_rate_pct"]))
    if narrative is None:
        print("状态：%s" % brief["status"])
        print(brief.get("hint", ""))
        return

    print("状态：%s（%s）" % (
        brief["status"],
        "模型生成，已通过校验" if narrative["source"] == "llm" else "规则版"
    ))
    meta = brief["llm"]
    print("模型：%s %s；调用 %s 次，耗时 %s 毫秒，token %s"
          % (meta.get("provider") or "-", meta.get("model") or "-",
             meta["attempts"], meta["latency_ms"],
             meta["usage"].get("total_tokens")))
    if meta.get("error"):
        print("模型未生效：%s（%s）"
              % (meta["error"].get("reason"), meta["error"].get("message")))
    print("-" * 72)
    print("【总体评价】" + narrative["summary"])
    sections = (
        ("关键发现", "key_findings",
         lambda item: "[%s] %s" % (item["finding_ref"], item["text"])),
        ("可能原因（假设，不代表结论）", "root_cause_hypotheses",
         lambda item: "%s（依据 %s；置信度 %s）"
         % (item["hypothesis"], "、".join(item["basis_refs"]), item["confidence"])),
        ("操作建议", "actions",
         lambda item: "[%s → %s] %s（关联 %s）"
         % (item["priority"], item["target_role"], item["action"],
            item.get("related_ref") or "—")),
        ("风险提示", "risks", lambda item: item),
        ("数据缺口", "data_gaps", lambda item: item),
    )
    for title, field, render in sections:
        if narrative[field]:
            print("【%s】" % title)
            for item in narrative[field]:
                print("  · " + render(item))
    print("-" * 72)
    print("耗时（毫秒）：%s；已落库：%s"
          % (brief["timings_ms"], "是" if brief["persisted"] else "否"))


def main(argv=None):
    args = parse_args(argv)
    if args.scope == "batch" and not args.batch_no:
        print("scope=batch 时必须用 --batch-no 指定批次", file=sys.stderr)
        return 1

    status = llm_client.describe_configuration()
    print("AI 配置：%s（模型：%s）" % (status["mode"], status["model"] or "-"))
    for problem in status["problems"]:
        print("  配置问题：" + problem)

    try:
        mongodb.connect()
        brief = QualityBriefService.generate(
            args.scope,
            args.batch_no,
            include_suggestions=not args.no_suggestions,
            force_refresh=True,
            allow_fallback=not args.strict
        )
    except AppError as exc:
        print("生成失败：%s（code=%s）" % (exc.msg, exc.code), file=sys.stderr)
        return 1
    finally:
        mongodb.close()

    if args.json:
        print(json.dumps(brief, ensure_ascii=False, indent=2))
    else:
        print_brief(brief)
    return 2 if brief["status"] == "NO_DATA" else 0


if __name__ == "__main__":
    sys.exit(main())
