"""AI 质量简报编排服务：采集 → 诊断 → 上下文 → LLM → 校验/修复/降级 → 落库。

一次生成的流程：
    身份与角色（路由层）→ 缓存 → 限流 → 采集 → 诊断 → NO_DATA 短路
    → 上下文 → LLM（重试、修复共享时间预算）→ 校验 → 降级或 5032 → 落库 → 清理历史

失败语义（设计文档 §12）：
- 外部依赖（LLM、MongoDB）的问题不阻断主结果：LLM 失败降级为规则版简报，
  落库失败只记日志（persisted=false）；
- 数据源（Vastbase）的问题如实报错（404 / 5031），不做任何猜测性输出；
- 未通过校验的模型文本绝不通过接口返回，只存库用于复盘。
"""

import copy
import logging
import re
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional, Tuple

import psycopg2
from pymongo.errors import DuplicateKeyError, PyMongoError

from app.ai import analysis, fallback, llm_client, prompts, validator
from app.config import settings
from app.core.errors import (
    AppError, ErrorCode, ai_unavailable, bad_request, forbidden, not_found,
    vastbase_unavailable
)
from app.db.indexes import AI_BRIEF_COLLECTION, INDEXES
from app.db.mongodb import mongodb
from app.db.vastbase import vastbase
from app.services.quality_analysis_service import DISPLAY_TZ, QualityAnalysisService

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
SCOPE_TYPES = ("global", "batch")
METRIC_BLOCKS = (
    "measurement", "defect_types", "trend", "equipment", "retest",
    "temperature_evidence", "data_quality"
)
NO_DATA_HINT = (
    "所选范围内没有最终检测数据（该批次可能尚未录入检测），"
    "请改用有检测数据的批次或全局范围"
)
# 剩余预算低于这个值就不再发起调用（否则必然超时）
MIN_CALL_SECONDS = 2.0
# 等待并发名额的最长时间
SEMAPHORE_WAIT_SECONDS = 3.0

BRIEF_ID_RE = re.compile(r"^QB-\d{8}-[0-9a-f]{8}$")
_USER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,31}$")

# 属于配置问题的失败原因：llm.status 直接写原因，其余运行期失败统一记为 error
_CONFIGURATION_REASONS = ("not_configured", "disabled", "insecure_endpoint")
# 只存库、不通过接口返回的字段
_DB_ONLY_FIELDS = {
    "_id", "scope_key", "role_code", "input_context", "raw_outputs",
    "timings_detail"
}
_SUMMARY_FIELDS = {
    "brief_id": 1, "scope": 1, "status": 1, "generated_at": 1,
    "requested_by": 1, "llm.status": 1, "llm.model": 1,
    "narrative.summary": 1
}


class _Runtime:
    """进程内的限流、缓存与并发控制（单进程部署，不引入 Redis）。

    多进程部署（例如 uvicorn --workers N）时各进程独立计数，
    限流阈值与缓存都是按进程生效的。
    """

    def __init__(self, concurrency: int) -> None:
        self.lock = threading.Lock()
        self.requests: Dict[str, Deque[float]] = {}
        self.cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self.semaphore = threading.BoundedSemaphore(max(1, concurrency))
        self.indexes_ready = False


_runtime = _Runtime(settings.AI_MAX_CONCURRENCY)


def reset_runtime(concurrency: Optional[int] = None) -> None:
    """清空限流窗口与缓存并重置并发信号量（测试使用）。"""
    global _runtime
    _runtime = _Runtime(
        settings.AI_MAX_CONCURRENCY if concurrency is None else concurrency
    )


# ----------------------------------------------------------------------
# 范围、时间等小工具
# ----------------------------------------------------------------------
def normalize_scope(
    scope_type: Optional[str], batch_no: Optional[str]
) -> Tuple[str, Optional[str]]:
    """校验范围参数组合；路由层已由 Pydantic 校验，这里供脚本与直接调用兜底。"""
    if scope_type not in SCOPE_TYPES:
        raise bad_request("scope 只能是 batch 或 global")
    if scope_type == "batch" and not batch_no:
        raise bad_request("scope=batch 时必须提供 batch_no")
    if scope_type == "global" and batch_no:
        raise bad_request("scope=global 时不接受 batch_no，请去掉 batch_no")
    return scope_type, batch_no


def scope_key(scope_type: str, batch_no: Optional[str]) -> str:
    """缓存键与落库的 scope_key：范围类型 + 批次号。"""
    return "batch:%s" % batch_no if scope_type == "batch" else "global"


def _elapsed_ms(mark: float) -> int:
    return int((time.perf_counter() - mark) * 1000)


def _iso(value: Any) -> Optional[str]:
    """库内时间（UTC）→ 北京时间的 ISO 字符串。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(DISPLAY_TZ).isoformat(timespec="seconds")
    return str(value)


def _metric_blocks(metrics: Dict[str, Any]) -> Dict[str, Any]:
    return {name: metrics.get(name) for name in METRIC_BLOCKS}


# ----------------------------------------------------------------------
# 身份、角色、限流
# ----------------------------------------------------------------------
def resolve_identity(user_id: Optional[str]) -> Dict[str, str]:
    """校验 X-User-Id：格式合法、用户存在且启用；返回 {user_id, role_code}。"""
    if not user_id or not _USER_ID_RE.match(user_id):
        raise bad_request(
            "缺少或无效的 X-User-Id 请求头", details={"header": "X-User-Id"}
        )
    try:
        row = vastbase.query_one(
            "SELECT u.user_id, u.is_active, r.role_code "
            "FROM sys_user u JOIN sys_role r ON r.role_id = u.role_id "
            "WHERE u.user_id = %s",
            (user_id,)
        )
    except psycopg2.Error as exc:
        raise vastbase_unavailable(
            "用户身份校验失败：%s" % str(exc).split("\n")[0][:200]
        )
    if row is None or not row.get("is_active"):
        raise bad_request("X-User-Id 对应的用户不存在或已停用：%s" % user_id)
    return {"user_id": user_id, "role_code": str(row["role_code"])}


def require_brief_role(identity: Dict[str, str]) -> None:
    """只有配置的角色（默认 ADMIN、QC）可以生成简报。"""
    allowed = settings.AI_BRIEF_ALLOWED_ROLES
    role_code = identity.get("role_code")
    if role_code not in allowed:
        raise forbidden(
            "当前角色无权生成 AI 质量简报",
            details={"role_code": role_code, "allowed_roles": list(allowed)}
        )


def _acquire_rate_slot(user_id: str) -> None:
    """按用户的滑动窗口限流（每分钟 AI_BRIEF_RATE_LIMIT_PER_MINUTE 次）。"""
    limit = settings.AI_BRIEF_RATE_LIMIT_PER_MINUTE
    if limit <= 0:
        return
    now = time.monotonic()
    with _runtime.lock:
        window = _runtime.requests.setdefault(user_id, deque())
        while window and now - window[0] >= 60.0:
            window.popleft()
        if len(window) >= limit:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "简报生成过于频繁（每分钟最多 %d 次），请稍后再试" % limit,
                http_status=429,
                details={"limit_per_minute": limit}
            )
        window.append(now)


# ----------------------------------------------------------------------
# 服务
# ----------------------------------------------------------------------
class QualityBriefService:
    """AI 质量简报的生成、读取与留痕。"""

    # ------------------------------------------------------------------
    # 生成
    # ------------------------------------------------------------------
    @staticmethod
    def generate(
        scope_type: str,
        batch_no: Optional[str] = None,
        *,
        user_id: Optional[str] = None,
        role_code: Optional[str] = None,
        include_suggestions: bool = True,
        force_refresh: bool = False,
        allow_fallback: bool = True,
        client: Optional[llm_client.OpenAICompatClient] = None
    ) -> Dict[str, Any]:
        """生成一份简报，返回接口 data（见设计文档 §11.2）。

        role_code：调用方的角色码，由路由层解析；直接调用（脚本）时跳过角色判断。
        client：LLM 客户端，默认按配置创建；测试可注入假客户端。
        """
        started = time.perf_counter()
        scope_type, batch_no = normalize_scope(scope_type, batch_no)
        key = scope_key(scope_type, batch_no)
        # 是否要建议会影响输出，不能共用同一份缓存
        cache_key = key if include_suggestions else key + "|no_suggestions"

        if not force_refresh:
            cached = QualityBriefService._cache_get(cache_key)
            # 严格模式承诺“拿不到模型简报就报错”，不能用它去命中降级结果
            if cached is not None and (allow_fallback or cached["status"] == "OK"):
                return cached

        requester = user_id or "SYSTEM"
        _acquire_rate_slot(requester)

        collected = QualityAnalysisService.collect(batch_no)
        timings: Dict[str, int] = {
            "collect": _elapsed_ms(started), "analyze": 0, "llm": 0,
            "validate": 0, "persist": 0, "total": 0
        }
        metrics = collected["metrics"]
        options = analysis.AnalysisOptions.from_settings()

        mark = time.perf_counter()
        outcome = analysis.analyze(metrics, options)
        analysis.trim_equipment(metrics, options.top_n)
        timings["analyze"] = _elapsed_ms(mark)
        findings = outcome["findings"]
        limits = outcome["evidence_limits"]

        generated_at = datetime.now(timezone.utc)
        context, trim_notes = prompts.build_context(
            scope_type=scope_type,
            batch_no=batch_no,
            metrics=metrics,
            findings=findings,
            evidence_limits=limits,
            rules_in_effect=collected["rules"],
            qualified_bounds=collected["qualified_bounds"],
            thresholds=options.as_meta(),
            include_suggestions=include_suggestions,
            max_chars=settings.AI_CONTEXT_MAX_CHARS,
            generated_at=generated_at
        )
        # 指纹只覆盖数据本身：建议库是静态文本，随 include_suggestions 变化，不计入
        data_hash = prompts.data_hash({
            name: value for name, value in context.items()
            if name != "suggestion_library"
        })

        llm_meta: Dict[str, Any] = {
            "status": "skipped",
            "provider": None,
            "model": None,
            "prompt_version": prompts.PROMPT_VERSION,
            "temperature": settings.AI_TEMPERATURE,
            "attempts": 0,
            "latency_ms": 0,
            "context_chars": 0,
            "usage": {
                "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0
            },
            "validation": {
                "passed": False, "unverified_numbers": [], "dangling_refs": []
            },
            "error": None
        }
        narrative: Optional[Dict[str, Any]] = None
        raw_outputs: List[str] = []
        failure: Optional[Tuple[str, str]] = None
        status = "NO_DATA"

        if outcome["status"] != "NO_DATA":
            ready, reason, message = llm_client.readiness()
            if not ready:
                failure = (reason or "not_configured", message or "")
                QualityBriefService._record_failure(llm_meta, *failure)
            else:
                narrative, raw_outputs, failure = QualityBriefService._run_llm(
                    prompts.canonical_json(context),
                    findings=findings,
                    grounding=validator.NumberGrounding(context),
                    include_suggestions=include_suggestions,
                    client=client if client is not None else llm_client.create_client(),
                    deadline=time.monotonic() + max(
                        settings.AI_BRIEF_BUDGET_SECONDS, 0.0
                    ),
                    llm_meta=llm_meta,
                    timings=timings
                )

            if narrative is not None:
                status = "OK"
            else:
                failure_reason, failure_message = failure or (
                    "upstream_error", "模型未返回可用结果"
                )
                if not allow_fallback:
                    raise ai_unavailable(
                        "AI 服务不可用：%s" % failure_message,
                        details={"reason": failure_reason}
                    )
                narrative = fallback.build_fallback_narrative(
                    scope_type=scope_type,
                    batch_no=batch_no,
                    kpi=metrics["kpi"],
                    findings=findings,
                    evidence_limits=limits,
                    include_suggestions=include_suggestions
                )
                status = "FALLBACK"

        brief: Dict[str, Any] = {
            "brief_id": QualityBriefService._new_brief_id(generated_at),
            "schema_version": SCHEMA_VERSION,
            "status": status,
            "scope": {
                "type": scope_type,
                "batch_no": batch_no,
                "batches": (metrics.get("scope") or {}).get("batches") or [],
                "model_ids": (metrics.get("scope") or {}).get("model_ids") or []
            },
            "generated_at": _iso(generated_at),
            "requested_by": requester,
            "data_hash": data_hash,
            "kpi": metrics["kpi"],
            "metrics": _metric_blocks(metrics),
            "findings": findings,
            "evidence_limits": limits,
            "narrative": narrative,
            "llm": llm_meta,
            "timings_ms": timings
        }
        if status == "NO_DATA":
            # 没有数据可诊断：不调用 LLM、不落库、不写缓存
            brief["cached"] = False
            brief["persisted"] = False
            brief["hint"] = NO_DATA_HINT
            timings["total"] = _elapsed_ms(started)
            return brief

        document = QualityBriefService._to_document(
            brief, key=key, role_code=role_code, generated_at=generated_at,
            context=context, raw_outputs=raw_outputs, collected=collected,
            trim_notes=trim_notes
        )
        mark = time.perf_counter()
        brief["persisted"] = QualityBriefService._persist(document)
        # 落库时编号撞车会被换掉，以库内编号为准
        brief["brief_id"] = document["brief_id"]
        timings["persist"] = _elapsed_ms(mark)
        brief["cached"] = False
        timings["total"] = _elapsed_ms(started)
        QualityBriefService._cache_put(cache_key, brief)

        logger.info(
            "AI 简报 %s scope=%s status=%s llm=%s reason=%s collect=%sms "
            "llm=%sms total=%sms",
            brief["brief_id"], key, status, llm_meta["status"],
            (llm_meta.get("error") or {}).get("reason"),
            timings["collect"], timings["llm"], timings["total"]
        )
        return brief

    # ------------------------------------------------------------------
    # LLM 调用：重试、修复、校验
    # ------------------------------------------------------------------
    @staticmethod
    def _record_failure(
        llm_meta: Dict[str, Any], reason: Optional[str], message: str
    ) -> None:
        reason = reason or "upstream_error"
        llm_meta["status"] = (
            reason if reason in _CONFIGURATION_REASONS else "error"
        )
        llm_meta["error"] = {"reason": reason, "message": message}

    @staticmethod
    def _chat_with_retry(
        client: Any,
        messages: List[Dict[str, str]],
        deadline: float,
        llm_meta: Dict[str, Any],
        timings: Dict[str, int]
    ) -> Tuple[Optional[llm_client.LLMResult], Optional[Tuple[str, str]]]:
        """一轮对话；可重试的错误退避后重试，且必须还有剩余预算。

        返回 (结果, None) 或 (None, (reason, message))。
        """
        attempt = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining < MIN_CALL_SECONDS:
                return None, (
                    "upstream_timeout", "剩余时间预算不足，未再调用模型服务"
                )
            mark = time.perf_counter()
            try:
                result = client.chat(
                    messages,
                    timeout=min(settings.AI_TIMEOUT_SECONDS, remaining)
                )
            except llm_client.LLMError as exc:
                timings["llm"] += _elapsed_ms(mark)
                llm_meta["attempts"] += 1
                attempt += 1
                if not exc.retryable or attempt > max(settings.AI_MAX_RETRIES, 0):
                    return None, (exc.reason, exc.message)
                time.sleep(min(0.5 * attempt, 2.0))
                continue
            except Exception as exc:  # 防御：未预期的异常也按上游故障降级，不让接口 500
                timings["llm"] += _elapsed_ms(mark)
                llm_meta["attempts"] += 1
                logger.exception("模型调用出现未预期错误")
                return None, (
                    "upstream_error",
                    "模型调用出现未预期错误（%s），已降级为规则版"
                    % type(exc).__name__
                )
            latency = _elapsed_ms(mark)
            timings["llm"] += latency
            llm_meta["attempts"] += 1
            llm_meta["latency_ms"] += latency
            for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
                llm_meta["usage"][name] += int(result.usage.get(name) or 0)
            return result, None

    @staticmethod
    def _run_llm(
        context_json: str,
        *,
        findings: List[Dict[str, Any]],
        grounding: validator.NumberGrounding,
        include_suggestions: bool,
        client: Any,
        deadline: float,
        llm_meta: Dict[str, Any],
        timings: Dict[str, int]
    ) -> Tuple[
        Optional[Dict[str, Any]], List[str], Optional[Tuple[str, str]]
    ]:
        """调用模型并校验输出；未通过时追加修复消息再试（AI_MAX_REPAIRS 次）。

        返回 (通过校验的 narrative 或 None, 模型原始输出列表, 失败原因或 None)。
        未通过校验的文本只会出现在原始输出列表里，由调用方决定是否存库。
        """
        llm_meta["provider"] = getattr(client, "provider", settings.AI_PROVIDER)
        llm_meta["model"] = getattr(client, "model", None)
        llm_meta["context_chars"] = len(context_json)
        finding_ids = [finding["id"] for finding in findings]
        finding_titles = {
            finding["id"]: finding["title"] for finding in findings
        }

        acquired = _runtime.semaphore.acquire(timeout=SEMAPHORE_WAIT_SECONDS)
        if not acquired:
            QualityBriefService._record_failure(
                llm_meta, "busy", "AI 服务繁忙（并发已占满），请稍后重试"
            )
            return None, [], ("busy", llm_meta["error"]["message"])

        try:
            messages: List[Dict[str, str]] = [
                {"role": "system",
                 "content": prompts.render_system_prompt(include_suggestions)},
                {"role": "user", "content": context_json}
            ]
            raw_outputs: List[str] = []
            repairs_left = max(settings.AI_MAX_REPAIRS, 0)
            while True:
                result, error = QualityBriefService._chat_with_retry(
                    client, messages, deadline, llm_meta, timings
                )
                if error is not None:
                    QualityBriefService._record_failure(llm_meta, *error)
                    return None, raw_outputs, error

                raw_outputs.append(result.content)
                mark = time.perf_counter()
                narrative = None
                invalid: Optional[validator.OutputInvalid] = None
                try:
                    if result.finish_reason == "length":
                        raise validator.OutputInvalid(
                            ["输出因长度上限被截断。请按篇幅硬预算大幅精简："
                             "全文不超过 700 字、每条说明不超过 60 字、"
                             "条目数减半，重新输出完整的 JSON 对象"]
                        )
                    narrative, validation = validator.validate_narrative(
                        result.content,
                        finding_ids=finding_ids,
                        finding_titles=finding_titles,
                        grounding=grounding
                    )
                except validator.OutputInvalid as exc:
                    invalid = exc
                except Exception as exc:  # 防御：模型输出千奇百怪，不能因此让接口 500
                    logger.exception("校验模型输出时出现未预期错误")
                    invalid = validator.OutputInvalid(
                        ["输出结构无法解析，请重新输出完整的 JSON 对象"],
                        detail={"unexpected_error": type(exc).__name__}
                    )
                timings["validate"] += _elapsed_ms(mark)

                if invalid is not None:
                    llm_meta["validation"] = {
                        "passed": False,
                        "unverified_numbers": (
                            invalid.detail.get("unverified_numbers") or []
                        )[:12],
                        "issues": invalid.issues[:12]
                    }
                    if repairs_left <= 0:
                        error = (
                            "invalid_output",
                            "模型输出未通过校验：%s" % invalid
                        )
                        QualityBriefService._record_failure(llm_meta, *error)
                        return None, raw_outputs, error
                    repairs_left -= 1
                    messages = messages + [
                        {"role": "assistant", "content": result.content},
                        {"role": "user",
                         "content": prompts.repair_prompt(invalid.issues)}
                    ]
                    continue

                llm_meta["status"] = "ok"
                llm_meta["validation"] = validation
                if not include_suggestions:
                    # 请求方不要建议：提示词已要求 actions 为空，这里保证约定成立
                    narrative["actions"] = []
                return narrative, raw_outputs, None
        finally:
            _runtime.semaphore.release()

    # ------------------------------------------------------------------
    # 缓存（进程内）
    # ------------------------------------------------------------------
    @staticmethod
    def _cache_get(key: str) -> Optional[Dict[str, Any]]:
        ttl = settings.AI_BRIEF_CACHE_TTL_SECONDS
        if ttl <= 0:
            return None
        now = time.monotonic()
        with _runtime.lock:
            entry = _runtime.cache.get(key)
            if entry is None:
                return None
            created, brief = entry
            if now - created > ttl:
                _runtime.cache.pop(key, None)
                return None
            cached = copy.deepcopy(brief)
        cached["cached"] = True
        return cached

    @staticmethod
    def _cache_put(key: str, brief: Dict[str, Any]) -> None:
        if settings.AI_BRIEF_CACHE_TTL_SECONDS <= 0:
            return
        with _runtime.lock:
            _runtime.cache[key] = (time.monotonic(), copy.deepcopy(brief))

    # ------------------------------------------------------------------
    # 留痕（MongoDB）
    # ------------------------------------------------------------------
    @staticmethod
    def _collection():
        """简报集合；首次使用时确保本集合的索引（失败不阻断，只影响查询速度）。"""
        if not _runtime.indexes_ready:
            try:
                database = mongodb.get_database()
                for name, (keys, unique) in INDEXES[AI_BRIEF_COLLECTION].items():
                    database[AI_BRIEF_COLLECTION].create_index(
                        list(keys), name=name, unique=unique
                    )
                _runtime.indexes_ready = True
            except PyMongoError as exc:
                logger.warning("ai_briefings 索引确保失败（不影响生成）：%s", str(exc)[:200])
        return mongodb.get_collection(AI_BRIEF_COLLECTION)

    @staticmethod
    def _new_brief_id(generated_at: datetime) -> str:
        return "QB-%s-%s" % (
            generated_at.astimezone(DISPLAY_TZ).strftime("%Y%m%d"),
            uuid.uuid4().hex[:8]
        )

    @staticmethod
    def _to_document(
        brief: Dict[str, Any],
        *,
        key: str,
        role_code: Optional[str],
        generated_at: datetime,
        context: Dict[str, Any],
        raw_outputs: List[str],
        collected: Dict[str, Any],
        trim_notes: List[str]
    ) -> Dict[str, Any]:
        """接口对象 → 落库文档（补 scope_key、输入上下文、模型原始文本等）。"""
        document = {
            name: value for name, value in brief.items()
            if name not in ("cached", "persisted")
        }
        document["generated_at"] = generated_at
        document["schema_version"] = SCHEMA_VERSION
        document["scope_key"] = key
        document["role_code"] = role_code
        document["input_context"] = context
        document["raw_outputs"] = raw_outputs
        document["llm"] = dict(brief["llm"], raw_output=raw_outputs)
        document["timings_detail"] = {
            "queries": collected["timings_ms"],
            "trim_steps": trim_notes
        }
        return document

    @staticmethod
    def _persist(document: Dict[str, Any]) -> bool:
        """写入 ai_briefings；任何失败都只记日志，不影响接口返回。"""
        try:
            collection = QualityBriefService._collection()
            try:
                collection.insert_one(dict(document))
            except DuplicateKeyError:
                # 8 位十六进制的随机后缀撞车（概率极低）：换一个编号重写一次
                document["brief_id"] = QualityBriefService._new_brief_id(
                    datetime.now(timezone.utc)
                )
                collection.insert_one(dict(document))
        except PyMongoError as exc:
            logger.warning("简报落库失败（不影响返回）：%s", str(exc)[:200])
            return False
        QualityBriefService._housekeeping(document["scope_key"])
        return True

    @staticmethod
    def _housekeeping(key: str) -> None:
        """每个范围只保留最近 AI_BRIEF_HISTORY_LIMIT 份。"""
        limit = settings.AI_BRIEF_HISTORY_LIMIT
        if limit <= 0:
            return
        try:
            collection = QualityBriefService._collection()
            stale = collection.find(
                {"scope_key": key}, {"_id": 1}
            ).sort("generated_at", -1).skip(limit)
            ids = [item["_id"] for item in stale]
            if ids:
                collection.delete_many({"_id": {"$in": ids}})
        except PyMongoError as exc:
            logger.warning("简报历史清理失败：%s", str(exc)[:200])

    @staticmethod
    def _to_response(document: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """落库文档 → 接口对象：去掉只存库的字段，时间转北京时间。"""
        if not document:
            return None
        brief = {
            name: value for name, value in document.items()
            if name not in _DB_ONLY_FIELDS
        }
        llm_meta = dict(document.get("llm") or {})
        llm_meta.pop("raw_output", None)
        brief["llm"] = llm_meta
        brief["generated_at"] = _iso(document.get("generated_at"))
        brief["cached"] = False
        brief["persisted"] = True
        return brief

    # ------------------------------------------------------------------
    # 读取
    # ------------------------------------------------------------------
    @staticmethod
    def latest(
        scope_type: str, batch_no: Optional[str] = None
    ) -> Dict[str, Any]:
        """某范围最近一份简报；不触发 LLM 调用。"""
        scope_type, batch_no = normalize_scope(scope_type, batch_no)
        document = QualityBriefService._collection().find_one(
            {"scope_key": scope_key(scope_type, batch_no)},
            sort=[("generated_at", -1)]
        )
        if document is None:
            raise not_found(
                "该范围尚未生成过简报", details={"scope": scope_type, "batch_no": batch_no}
            )
        return QualityBriefService._to_response(document)

    @staticmethod
    def get_brief(brief_id: str) -> Dict[str, Any]:
        if not BRIEF_ID_RE.match(brief_id or ""):
            raise not_found("简报不存在：%s" % brief_id)
        document = QualityBriefService._collection().find_one({"brief_id": brief_id})
        if document is None:
            raise not_found("简报不存在：%s" % brief_id)
        return QualityBriefService._to_response(document)

    @staticmethod
    def list_briefs(
        page: int = 1,
        page_size: int = 20,
        batch_no: Optional[str] = None
    ) -> Dict[str, Any]:
        """历史简报分页摘要，最新在前；MongoDB 异常由全局处理器转 5030。"""
        query: Dict[str, Any] = {}
        if batch_no:
            query["scope.batch_no"] = batch_no
        collection = QualityBriefService._collection()
        total = collection.count_documents(query)
        items = []
        for document in collection.find(query, _SUMMARY_FIELDS).sort(
            "generated_at", -1
        ).skip((page - 1) * page_size).limit(page_size):
            items.append({
                "brief_id": document.get("brief_id"),
                "scope": document.get("scope") or {},
                "status": document.get("status"),
                "generated_at": _iso(document.get("generated_at")),
                "requested_by": document.get("requested_by"),
                "llm": {
                    "status": (document.get("llm") or {}).get("status"),
                    "model": (document.get("llm") or {}).get("model")
                },
                "summary": (document.get("narrative") or {}).get("summary")
            })
        pages = int(total / page_size) + (1 if total % page_size else 0)
        return {
            "total": total, "page": page, "page_size": page_size,
            "pages": pages, "items": items
        }

    # ------------------------------------------------------------------
    # 只做结构化分析（不调用 LLM、不落库）
    # ------------------------------------------------------------------
    @staticmethod
    def analyze_only(
        scope_type: str, batch_no: Optional[str] = None
    ) -> Dict[str, Any]:
        """返回聚合指标、发现、数据缺口，以及实际会送给 LLM 的上下文。"""
        started = time.perf_counter()
        scope_type, batch_no = normalize_scope(scope_type, batch_no)
        collected = QualityAnalysisService.collect(batch_no)
        metrics = collected["metrics"]
        options = analysis.AnalysisOptions.from_settings()

        mark = time.perf_counter()
        outcome = analysis.analyze(metrics, options)
        analysis.trim_equipment(metrics, options.top_n)
        analyze_ms = _elapsed_ms(mark)

        generated_at = datetime.now(timezone.utc)
        context, trim_notes = prompts.build_context(
            scope_type=scope_type,
            batch_no=batch_no,
            metrics=metrics,
            findings=outcome["findings"],
            evidence_limits=outcome["evidence_limits"],
            rules_in_effect=collected["rules"],
            qualified_bounds=collected["qualified_bounds"],
            thresholds=options.as_meta(),
            include_suggestions=True,
            max_chars=settings.AI_CONTEXT_MAX_CHARS,
            generated_at=generated_at
        )
        scope = metrics.get("scope") or {}
        return {
            "generated_at": _iso(generated_at),
            "scope": {
                "type": scope_type,
                "batch_no": batch_no,
                "batches": scope.get("batches") or [],
                "model_ids": scope.get("model_ids") or []
            },
            "status": outcome["status"],
            "kpi": metrics["kpi"],
            "metrics": _metric_blocks(metrics),
            "findings": outcome["findings"],
            "evidence_limits": outcome["evidence_limits"],
            "data_hash": prompts.data_hash({
                name: value for name, value in context.items()
                if name != "suggestion_library"
            }),
            "context": context,
            "context_chars": len(prompts.canonical_json(context)),
            "trim_steps": trim_notes,
            "timings_ms": {
                "collect": _elapsed_ms(started) - analyze_ms,
                "analyze": analyze_ms,
                "total": _elapsed_ms(started)
            }
        }
