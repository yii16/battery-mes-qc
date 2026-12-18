import json
import os
from pathlib import Path
from typing import Any, Dict, List, Tuple

from dotenv import load_dotenv

# 加载 backend/.env
BASE_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BASE_DIR / ".env")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_list(name: str, default: str) -> List[str]:
    """逗号分隔的字符串列表；去空白、去空项、保持原顺序。"""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        raw = default
    return [item.strip() for item in raw.split(",") if item.strip()]


def _env_json_object(name: str) -> Dict[str, Any]:
    """JSON 对象形式的配置项（如 AI_EXTRA_BODY）；为空或解析失败时返回空对象。"""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _env_float_pair(name: str, default: str) -> Tuple[float, float]:
    """形如 "1.0,3.0" 的数值对；解析失败回退默认值。"""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        raw = default
    parts = [item.strip() for item in raw.split(",") if item.strip()]
    try:
        first, second = float(parts[0]), float(parts[1])
    except (IndexError, ValueError):
        first, second = (float(item) for item in default.split(","))
    return first, second


class Settings:
    APP_NAME = os.getenv(
        "APP_NAME",
        "新能源动力电池电芯化成分容与分选质检系统"
    )

    APP_VERSION = "1.0.0"

    DEBUG = os.getenv("DEBUG", "true").lower() == "true"

    # ---------------------------------------------------------------
    # MongoDB（B 负责）
    # ---------------------------------------------------------------
    MONGODB_URI = os.getenv(
        "MONGODB_URI",
        "mongodb://localhost:27017"
    )

    MONGODB_DATABASE = os.getenv(
        "MONGODB_DATABASE",
        "battery_mes"
    )

    MONGODB_SERVER_SELECTION_TIMEOUT_MS = _env_int(
        "MONGODB_SERVER_SELECTION_TIMEOUT_MS", 5000
    )
    MONGODB_CONNECT_TIMEOUT_MS = _env_int(
        "MONGODB_CONNECT_TIMEOUT_MS", 5000
    )
    MONGODB_MAX_POOL_SIZE = _env_int("MONGODB_MAX_POOL_SIZE", 50)

    # 单个曲线文档最多采样点数；超出由请求层拒绝，避免触发 16MB 文档上限
    CURVE_MAX_POINTS = _env_int("CURVE_MAX_POINTS", 100000)

    # ---------------------------------------------------------------
    # Vastbase G100（A 负责表结构与连接信息，B 只使用）
    # 未配置时关系库相关接口返回 503，但 MongoDB 业务不受影响。
    # ---------------------------------------------------------------
    VASTBASE_HOST = os.getenv("VASTBASE_HOST", "")
    VASTBASE_PORT = _env_int("VASTBASE_PORT", 5432)
    VASTBASE_DATABASE = os.getenv("VASTBASE_DATABASE", "")
    VASTBASE_USER = os.getenv("VASTBASE_USER", "")
    VASTBASE_PASSWORD = os.getenv("VASTBASE_PASSWORD", "")
    # 可选：schema 名，留空使用连接默认 search_path
    VASTBASE_SCHEMA = os.getenv("VASTBASE_SCHEMA", "")
    VASTBASE_CONNECT_TIMEOUT = _env_int("VASTBASE_CONNECT_TIMEOUT", 5)
    VASTBASE_STATEMENT_TIMEOUT_MS = _env_int(
        "VASTBASE_STATEMENT_TIMEOUT_MS", 15000
    )
    VASTBASE_POOL_MIN = _env_int("VASTBASE_POOL_MIN", 1)
    VASTBASE_POOL_MAX = _env_int("VASTBASE_POOL_MAX", 5)
    # 曲线引用重试上限（配合 MongoDB outbox）
    CURVE_REF_MAX_ATTEMPTS = _env_int("CURVE_REF_MAX_ATTEMPTS", 10)

    # ---------------------------------------------------------------
    # AI 质量简报（LLM）：密钥只允许出现在 backend/.env，禁止写入代码与日志
    # ---------------------------------------------------------------
    # 总开关：关闭时 AI 接口照常可用，只返回规则版简报（status=FALLBACK）
    AI_ENABLED = _env_bool("AI_ENABLED", False)
    AI_PROVIDER = os.getenv("AI_PROVIDER", "openai_compat").strip()
    AI_BASE_URL = os.getenv("AI_BASE_URL", "").strip()
    AI_API_KEY = os.getenv("AI_API_KEY", "").strip()
    AI_MODEL = os.getenv("AI_MODEL", "").strip()
    # auto / on / off：是否携带 response_format={"type":"json_object"}
    AI_JSON_MODE = os.getenv("AI_JSON_MODE", "auto").strip().lower()
    AI_TIMEOUT_SECONDS = _env_float("AI_TIMEOUT_SECONDS", 20.0)
    AI_CONNECT_TIMEOUT_SECONDS = _env_float("AI_CONNECT_TIMEOUT_SECONDS", 5.0)
    AI_MAX_RETRIES = _env_int("AI_MAX_RETRIES", 1)
    AI_MAX_REPAIRS = _env_int("AI_MAX_REPAIRS", 1)
    AI_TEMPERATURE = _env_float("AI_TEMPERATURE", 0.2)
    # 输出上限需大于"篇幅预算合规输出"的规模并留余量：
    # 实测合规输出约 550 tokens，但模型偶发无视篇幅预算写到 1200+，
    # 上限过紧会被截断（JSON 不完整 → 降级），故默认 2000
    AI_MAX_TOKENS = _env_int("AI_MAX_TOKENS", 2000)
    AI_MAX_CONCURRENCY = _env_int("AI_MAX_CONCURRENCY", 2)
    # 附加请求体（JSON 对象）：透传服务商特有参数，
    # 如思考型模型关闭思考 {"enable_thinking": false}；解析失败按空对象处理
    AI_EXTRA_BODY = _env_json_object("AI_EXTRA_BODY")
    # 一次请求内全部 LLM 调用（含重试、修复）共享的总时限
    AI_BRIEF_BUDGET_SECONDS = _env_float("AI_BRIEF_BUDGET_SECONDS", 26.0)

    # 简报接口：角色、限流、缓存、历史
    AI_BRIEF_ALLOWED_ROLES = tuple(
        _env_list("AI_BRIEF_ALLOWED_ROLES", "ADMIN,QC")
    )
    AI_BRIEF_RATE_LIMIT_PER_MINUTE = _env_int(
        "AI_BRIEF_RATE_LIMIT_PER_MINUTE", 6
    )
    AI_BRIEF_CACHE_TTL_SECONDS = _env_int("AI_BRIEF_CACHE_TTL_SECONDS", 300)
    AI_BRIEF_HISTORY_LIMIT = _env_int("AI_BRIEF_HISTORY_LIMIT", 100)
    AI_CONTEXT_MAX_CHARS = _env_int("AI_CONTEXT_MAX_CHARS", 12000)

    # 诊断规则阈值（不良率目标区间来自中期汇报“控制在 1%~3%”）
    AI_ANALYSIS_TARGET_DEFECT_PCT = _env_float_pair(
        "AI_ANALYSIS_TARGET_DEFECT_PCT", "1.0,3.0"
    )
    AI_ANALYSIS_TARGET_TOLERANCE_PP = _env_float(
        "AI_ANALYSIS_TARGET_TOLERANCE_PP", 0.5
    )
    AI_ANALYSIS_Z_THRESHOLD = _env_float("AI_ANALYSIS_Z_THRESHOLD", 3.0)
    AI_ANALYSIS_MIN_SAMPLE = _env_int("AI_ANALYSIS_MIN_SAMPLE", 30)
    # 温度相关性最小配对数（机柜级配对上限 = 机柜数，不能沿用 30）
    AI_ANALYSIS_CORR_MIN_PAIRS = _env_int("AI_ANALYSIS_CORR_MIN_PAIRS", 8)
    AI_ANALYSIS_TOP_N = _env_int("AI_ANALYSIS_TOP_N", 10)

    # 曲线温度证据（MongoDB，可选、可失败）
    AI_CURVE_EVIDENCE_ENABLED = _env_bool("AI_CURVE_EVIDENCE_ENABLED", True)
    AI_CURVE_EVIDENCE_MAX_DOCS = _env_int("AI_CURVE_EVIDENCE_MAX_DOCS", 2000)
    AI_CURVE_TEMP_ALERT_C = _env_float("AI_CURVE_TEMP_ALERT_C", 45.0)
    AI_MASK_CELL_CODES = _env_bool("AI_MASK_CELL_CODES", False)


settings = Settings()
