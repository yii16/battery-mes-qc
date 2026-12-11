import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.core.responses import register_exception_handlers, success
from app.db.mongodb import mongodb
from app.db.vastbase import vastbase
from app.routers import (  # noqa: F401  路由注册清单
    ai,              # A：AI 质量简报（只读聚合 → LLM → 简报，落 MongoDB ai_briefings）
    base_data,       # A：主数据（型号/规则/批次/机柜/通道）
    curve_refs,      # B：双库联动（引用登记/补偿/一致性）
    curves,          # B：曲线数据
    dashboard,       # A：统计看板
    health,          # B：健康检查
    production,      # A：生产流程与质检
    templates        # B：工艺模板
)

logging.basicConfig(
    level=logging.DEBUG if settings.DEBUG else logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
# pymongo 的 DEBUG 日志会打印完整命令（含数据），默认降到 WARNING
logging.getLogger("pymongo").setLevel(logging.WARNING)
logging.getLogger("asyncio").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理。

    MongoDB 连接失败不阻止启动：健康检查会报告 degraded，
    便于在数据库暂时不可用时仍能查看 Swagger 与错误信息。
    """

    print("================================")
    print("电池化成分容与分选质检系统启动")
    print("================================")

    try:
        mongodb.connect()
        mongo_status = mongodb.check_connection()
        logger.info("MongoDB 状态: %s", mongo_status.get("status"))
    except Exception as exc:  # pragma: no cover - 启动容错
        logger.warning("MongoDB 启动连接失败: %s", exc)

    if vastbase.is_configured():
        logger.info("Vastbase 已配置: %s", vastbase.check_connection())
    else:
        logger.warning(
            "Vastbase 未配置（%s），双库联动接口将返回 503",
            ", ".join(vastbase.missing_settings())
        )

    # AI 简报：未启用或未配置时不阻止启动，接口只返回规则版简报
    from app.ai.llm_client import describe_configuration

    ai_config = describe_configuration()
    if ai_config["problems"]:
        logger.warning(
            "AI 质量简报：%s；%s",
            ai_config["mode"],
            "；".join(ai_config["problems"])
        )
    else:
        logger.info("AI 质量简报：%s", ai_config["mode"])

    yield

    mongodb.close()
    vastbase.close()

    print("系统已关闭")


app = FastAPI(
    title=settings.APP_NAME,
    description="新能源动力电池电芯化成分容与分选质检系统后端 API",
    version=settings.APP_VERSION,
    lifespan=lifespan
)

register_exception_handlers(app)


# 跨域配置，方便 Vue3 前端联调
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8080",
        "http://127.0.0.1:8080"
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"]
)


# 注册路由（B：MongoDB 业务；A：Vastbase 业务与 AI 简报）
app.include_router(health.router)
app.include_router(curves.router)
app.include_router(templates.router)
app.include_router(curve_refs.router)
app.include_router(base_data.router)
app.include_router(production.router)
app.include_router(dashboard.router)
app.include_router(ai.router)


@app.get("/")
def root():
    return success({
        "system": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "message": "后端服务运行正常",
        "docs": "/docs",
        "health": "/api/health"
    })
