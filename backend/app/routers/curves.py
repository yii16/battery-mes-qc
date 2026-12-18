"""曲线数据 API。

统一返回信封：{"code": 200, "msg": "success", "data": ...}
分页数据位于 data.items，服务端分页，单页最多 200 条。
"""

from typing import Literal, Optional

from fastapi import APIRouter, Query, Response

from app.core.responses import success
from app.schemas.curve import (
    CurveBatchCreate,
    CurveCreate,
    CurveUpdate
)
from app.services.batch_ref_service import BatchReferenceService
from app.services.curve_ref_service import curve_ref_service
from app.services.curve_service import CurveService

router = APIRouter(prefix="/api", tags=["曲线数据"])


@router.post("/curves", status_code=201)
def create_curve(payload: CurveCreate, response: Response):
    """新增曲线；MongoDB 保存后自动登记 Vastbase 引用。

    - 新建或重复提交都会尝试登记，便于补齐历史漏登记数据；
    - Vastbase 不可用时登记结果进入 outbox，不影响曲线写入；
    - 重复业务键仍返回已有文档（HTTP 200）。
    """

    # 1. 保存 MongoDB
    result = CurveService.create_curve(payload.model_dump())

    # 2. 无论新建还是重复提交，都尝试登记引用
    mongo_doc_id = result.get("mongo_doc_id") or result.get("id")
    registration = curve_ref_service.register_by_id(mongo_doc_id)

    # 3. 返回引用登记结果
    result["reference_registration"] = registration

    # 4. 重复记录返回 HTTP 200
    if not result.get("created"):
        response.status_code = 200
    return success(result, msg=result.pop("message", "success"))


@router.post("/curves/batch")
def create_curves_batch(payload: CurveBatchCreate, response: Response):
    """批量幂等写入，并按 register_refs 自动登记引用。

    - MongoDB 成功即保留原有 created/updated/skipped/errors 字段；
    - register_refs=true 时，仅对有效 mongo_doc_id 登记；
    - 登记结果逐条合并到 items，并在 data.reference_registration 汇总；
    - 有待补偿任务时返回 HTTP 202，否则 200。
    """

    curves = [curve.model_dump() for curve in payload.curves]
    result = CurveService.bulk_upsert(curves, overwrite=payload.overwrite)

    if not payload.register_refs:
        result["reference_registration"] = {
            "enabled": False,
            "status": "disabled",
            "total": 0,
            "registered": 0,
            "queued": 0,
            "errors": 0,
            "chunks": 0,
            "items": []
        }
        for item in result.get("items", []):
            item["reference_registration"] = {"status": "disabled"}
        return success(result)

    documents = []
    origin_indices = []
    for item in result.get("items", []):
        index = item.get("index")
        if item.get("action") not in ("created", "updated", "skipped"):
            continue
        if not item.get("mongo_doc_id"):
            continue
        if index is None or index >= len(curves):
            continue

        raw = curves[index]
        documents.append({
            "mongo_doc_id": item["mongo_doc_id"],
            "cell_code": raw.get("cell_code"),
            "batch_no": raw.get("batch_no"),
            "bind_id": raw.get("bind_id"),
            "process_type": raw.get("process_type"),
            "step_no": raw.get("step_no"),
            "step_name": raw.get("step_name")
        })
        origin_indices.append(index)

    if documents:
        registration = BatchReferenceService().register_documents(documents)
        remapped = []
        for reg_item in registration.get("items", []):
            position = reg_item.get("index")
            if isinstance(position, int) and 0 <= position < len(origin_indices):
                reg_item = dict(reg_item)
                reg_item["index"] = origin_indices[position]
            remapped.append(reg_item)
        registration["items"] = remapped
        registration["enabled"] = True
        if registration.get("queued", 0) > 0 and (
            registration.get("registered", 0) > 0
            or registration.get("errors", 0) > 0
        ):
            registration["status"] = "partial"
        elif registration.get("queued", 0) > 0:
            registration["status"] = "queued"
        elif registration.get("errors", 0) > 0:
            registration["status"] = "error"
        else:
            registration["status"] = "all_registered"
    else:
        registration = {
            "enabled": True,
            "status": "no_valid_documents",
            "total": 0,
            "registered": 0,
            "queued": 0,
            "errors": 0,
            "chunks": 0,
            "items": []
        }

    result["reference_registration"] = registration
    reg_by_index = {
        item["index"]: item for item in registration.get("items", [])
    }
    for item in result.get("items", []):
        item["reference_registration"] = reg_by_index.get(
            item.get("index"),
            {
                "status": "not_attempted",
                "reason": "MongoDB 写入未成功，未登记引用"
            }
        )

    if registration.get("queued", 0) > 0:
        response.status_code = 202
    return success(result)


@router.get("/curves/stats")
def curve_stats(
    batch_no: str = Query(..., min_length=1, max_length=64),
    process_type: Optional[Literal["FORMATION", "GRADING"]] = Query(default=None)
):
    """批次曲线统计（MongoDB Aggregation）。"""

    return success({
        "batch_no": batch_no,
        "process_type": process_type,
        "stats": CurveService.stats_by_batch(batch_no, process_type)
    })


@router.get("/curves")
def list_curves(
    cell_code: Optional[str] = Query(default=None, max_length=64),
    batch_no: Optional[str] = Query(default=None, max_length=64),
    process_type: Optional[Literal["FORMATION", "GRADING"]] = Query(default=None),
    step_no: Optional[int] = Query(default=None, ge=1),
    bind_id: Optional[int] = Query(default=None, ge=1),
    step_status: Optional[Literal["PENDING", "RUNNING", "COMPLETED", "ABORTED"]] = Query(default=None),
    include_archived: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200)
):
    """分页查询曲线概要（不含 points）。"""

    data = CurveService.list_curves(
        cell_code=cell_code,
        batch_no=batch_no,
        process_type=process_type,
        step_no=step_no,
        bind_id=bind_id,
        step_status=step_status,
        include_archived=include_archived,
        page=page,
        page_size=page_size
    )
    return success(data)


@router.get("/cells/{cell_code}/curves")
def list_cell_curves(
    cell_code: str,
    process_type: Optional[Literal["FORMATION", "GRADING"]] = Query(default=None),
    include_archived: bool = Query(default=False),
    include_analysis: bool = Query(default=False)
):
    """按电芯查询全部工步概要，供追溯页/曲线选择使用。"""

    data = CurveService.list_cell_curves(
        cell_code=cell_code,
        process_type=process_type,
        include_archived=include_archived,
        include_analysis=include_analysis
    )
    return success(data)


@router.get("/curves/{doc_id}")
def get_curve(
    doc_id: str,
    max_points: int = Query(
        default=2000, ge=0, le=20000,
        description="最多返回的采样点数；0 表示不抽稀"
    ),
    include_analysis: bool = Query(default=False)
):
    """查询曲线详情（默认按 max_points 抽稀，便于前端绘图）。"""

    document = CurveService.get_by_id(
        doc_id, include_points=True, max_points=max_points
    )
    if include_analysis:
        document["analysis"] = CurveService.analyze(doc_id)["analysis"]
    return success(document)


@router.get("/curves/{doc_id}/analysis")
def analyze_curve(doc_id: str):
    """MongoDB 聚合分析：极值、均值、梯形积分电量。"""

    return success(CurveService.analyze(doc_id))


@router.patch("/curves/{doc_id}")
def update_curve(doc_id: str, payload: CurveUpdate):
    """修改工步状态或测试元数据。"""

    result = CurveService.update_curve(
        doc_id, payload.model_dump(exclude_unset=True)
    )
    return success(result, msg=result.pop("message", "success"))


@router.post("/curves/{doc_id}/archive")
def archive_curve(
    doc_id: str,
    reason: Optional[str] = Query(default=None, max_length=200)
):
    """归档曲线（软删除）。"""

    result = CurveService.archive_curve(doc_id, reason=reason)
    return success(result, msg=result.pop("message", "success"))


@router.delete("/curves/{doc_id}")
def delete_curve(doc_id: str):
    """物理删除；被引用或无法核验引用时拒绝（请改用归档）。"""

    meta = CurveService.get_meta(doc_id)
    curve_ref_service.assert_deletable(meta)
    result = CurveService.delete_curve(doc_id)
    return success(result, msg=result.pop("message", "success"))
