"""系统健康检查。

整体状态只反映 B 负责的链路：
- MongoDB 不可用 -> degraded（曲线/模板接口不可用）；
- Vastbase 未配置/异常 -> degraded（双库联动接口不可用，MongoDB 业务仍正常）。
"""

from fastapi import APIRouter

from app.config import settings
from app.core.errors import mongodb_unavailable
from app.core.responses import success
from app.db.mongodb import mongodb
from app.db.vastbase import vastbase
from app.services.outbox_service import OutboxService

router = APIRouter(
    prefix="/api",
    tags=["系统健康检查"]
)


@router.get("/health")
def health_check():
    """系统健康检查（依赖不可用时仍返回 200，具体状态见 data）。"""

    mongo_status = mongodb.check_connection()
    vastbase_status = vastbase.check_connection()

    outbox = {"pending": None, "failed": None}
    if mongo_status.get("status") == "connected":
        try:
            outbox = {
                "pending": OutboxService.pending_count(),
                "failed": OutboxService.failed_count()
            }
        except Exception:  # 健康检查不允许因为统计失败而 500
            outbox = {"pending": None, "failed": None}

    degraded = (
        mongo_status.get("status") != "connected"
        or vastbase_status.get("status") != "connected"
    )

    return success({
        "status": "degraded" if degraded else "ok",
        "api": "ok",
        "version": settings.APP_VERSION,
        "mongodb": mongo_status,
        "vastbase": vastbase_status,
        "outbox": outbox
    })


@router.get("/health/live")
def live_check():
    """存活检查：进程是否存活。"""

    return success({"status": "alive"})


@router.get("/health/ready")
def ready_check():
    """就绪检查：MongoDB 可用才认为 B 的核心接口就绪。"""

    mongo_status = mongodb.check_connection()

    if mongo_status.get("status") != "connected":
        raise mongodb_unavailable(
            "MongoDB 不可用，服务未就绪",
            details={"mongodb": mongo_status}
        )

    return success({
        "status": "ready",
        "mongodb": mongo_status
    })
