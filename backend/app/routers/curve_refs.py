"""双库联动 API：曲线引用登记、outbox 补偿与一致性校验。

Vastbase 相关接口在 A 未提供连接信息前返回 503（code 5031）；
MongoDB 曲线/模板接口不受影响。
"""

from fastapi import APIRouter, Query, Response

from app.core.errors import not_found
from app.core.responses import success
from app.schemas.curve import (
    ReferenceBatchRegistrationRequest,
    ReferenceRegistrationRequest
)
from app.services.batch_ref_service import BatchReferenceService
from app.services.curve_ref_service import curve_ref_service
from app.services.outbox_service import OutboxService

router = APIRouter(prefix="/api/curve-refs", tags=["双库联动"])


@router.post("/batch", status_code=202)
def register_batch(
    payload: ReferenceBatchRegistrationRequest,
    response: Response
):
    """按 MongoDB 文档 ID 批量登记引用。

    - 全部成功：HTTP 200；
    - 有 queued（进入 outbox）：HTTP 202；
    - 部分失败仍返回逐条 items，不丢失成功项。
    """

    result = BatchReferenceService().register_by_ids(payload.mongo_doc_ids)
    if result.get("queued", 0) == 0:
        response.status_code = 200
    return success(result)


@router.post("", status_code=202)
def register_reference(
    payload: ReferenceRegistrationRequest,
    response: Response
):
    """把 MongoDB 曲线文档登记到 Vastbase 引用表。

    - 登记成功：HTTP 200，data.status = registered；
    - 关系库不可用/登记失败：HTTP 202，data.status = queued，任务进入 outbox。
    """

    result = curve_ref_service.register_by_id(payload.mongo_doc_id)
    if result.get("status") == "registered":
        response.status_code = 200
    return success(result)


@router.get("/pending")
def list_pending_tasks(
    limit: int = Query(default=50, ge=1, le=500),
    due_only: bool = Query(default=False)
):
    """查看待补偿的引用登记任务。"""

    items = OutboxService.list_pending(limit=limit, due_only=due_only)
    return success({
        "total": len(items),
        "pending_all": OutboxService.pending_count(),
        "failed_all": OutboxService.failed_count(),
        "items": items
    })


@router.post("/retry")
def retry_pending(limit: int = Query(default=20, ge=1, le=200)):
    """立即重试到期的 outbox 任务（需要 Vastbase 已配置）。"""

    return success(curve_ref_service.retry_pending(limit=limit))


@router.get("/by-doc/{mongo_doc_id}")
def list_references(mongo_doc_id: str):
    """查询某个 MongoDB 文档在关系库中的引用记录。"""

    return success(curve_ref_service.list_references(mongo_doc_id))


@router.get("/tasks/{mongo_doc_id}")
def get_outbox_task(mongo_doc_id: str):
    """查询某个文档的 outbox 任务（不访问 Vastbase）。"""

    task = OutboxService.get_by_doc(mongo_doc_id)
    if task is None:
        raise not_found(
            "该文档没有 outbox 任务", details={"mongo_doc_id": mongo_doc_id}
        )
    return success(task)


@router.get("/integrity/{cell_code}")
def verify_integrity(cell_code: str):
    """校验一颗电芯的 MongoDB 文档与关系库引用是否一致。"""

    return success(curve_ref_service.verify_cell_integrity(cell_code))
