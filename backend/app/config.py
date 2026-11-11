import os
from pathlib import Path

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


settings = Settings()
