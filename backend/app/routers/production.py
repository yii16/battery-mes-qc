"""生产流程与质检 API（Vastbase）：工单 / 上架 / 检测（复测）/ 分选 / 追溯。

状态机与生命周期规则见 app/services/production_service.py 模块注释；
非法流转、绑定冲突等由数据库触发器/部分唯一索引兜底，本层翻译为业务错误码。
"""

from typing import Literal, Optional

from fastapi import APIRouter, Header, Query

from app.core.responses import success
from app.schemas.production import (
    BindCreate,
    InspectionCreate,
    OrderCreate
)
from app.services.production_service import ProductionService

router = APIRouter(prefix="/api", tags=["生产流程与质检"])


# ---------------------------------------------------------------------------
# 工单
# ---------------------------------------------------------------------------
@router.get("/orders")
def list_orders(
    batch_no: Optional[str] = Query(default=None, max_length=64),
    order_status: Optional[Literal["CREATED", "RELEASED", "PROD", "DONE"]] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200)
):
    """工单分页查询；completed_quantity 按 SORTED 电芯数派生。"""
    return success(ProductionService.list_orders(
        page, page_size, batch_no, order_status
    ))


@router.post("/orders", status_code=201)
def create_order(payload: OrderCreate,
                 x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """创建工单（必须挂在已存在批次下，型号与批次一致）。"""
    return success(ProductionService.create_order(payload.model_dump(), x_user_id))


@router.post("/orders/{order_id}/release")
def release_order(order_id: str,
                  x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """下达工单（CREATED -> RELEASED，start_time 由触发器自动填充）。"""
    return success(ProductionService.release_order(order_id, x_user_id))


@router.post("/orders/{order_id}/start")
def start_order(order_id: str,
                x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """开工（RELEASED -> PROD，start_time 由触发器自动填充）。"""
    return success(ProductionService.start_order(order_id, x_user_id))


@router.post("/orders/{order_id}/finish")
def finish_order(order_id: str,
                 x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """完工（PROD -> DONE，finish_time 由触发器自动填充；未开工的工单被触发器拒绝）。"""
    return success(ProductionService.finish_order(order_id, x_user_id))


# ---------------------------------------------------------------------------
# 上架绑定
# ---------------------------------------------------------------------------
@router.post("/binds", status_code=201)
def create_bind(payload: BindCreate,
                x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """上架绑定；同一电芯/通道已有进行中绑定时返回 4009（部分唯一索引兜底）。"""
    return success(ProductionService.create_bind(payload.model_dump(), x_user_id))


@router.post("/binds/{bind_id}/complete")
def complete_bind(bind_id: int,
                  x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """下机：写 end_time；化成下机同时推进电芯生命周期到 AGING。"""
    return success(ProductionService.complete_bind(bind_id, x_user_id))


# ---------------------------------------------------------------------------
# 质检
# ---------------------------------------------------------------------------
@router.get("/inspections")
def list_inspections(
    batch_no: Optional[str] = Query(default=None, max_length=64),
    cell_code: Optional[str] = Query(default=None, max_length=64),
    allocated_grade: Optional[Literal["A", "B", "C", "REJECT", "PENDING"]] = Query(default=None),
    is_final: Optional[bool] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200)
):
    """分选/检测明细分页查询。"""
    return success(ProductionService.list_inspections(
        page, page_size, batch_no, cell_code, allocated_grade, is_final
    ))


@router.post("/inspections", status_code=201)
def add_inspection(payload: InspectionCreate,
                   x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """检测录入（同一电芯再次提交即复测）：旧最终记录置 is_final=false，
    新记录取 max(inspection_no)+1，并自动按批次重跑 fn_apply_sorting 定档。"""
    return success(ProductionService.add_inspection(payload.model_dump(), x_user_id))


@router.post("/batches/{batch_no}/sorting")
def run_sorting(batch_no: str,
                x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """手动触发整批全量分选（fn_apply_sorting 可重复执行）。"""
    return success(ProductionService.run_sorting(batch_no, x_user_id))


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------
@router.get("/cells")
def list_cells(
    batch_no: Optional[str] = Query(default=None, max_length=64),
    current_step: Optional[str] = Query(default=None, max_length=16),
    allocated_grade: Optional[str] = Query(default=None, max_length=16),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200)
):
    """电芯分页列表（10 万行大表必须带至少一个筛选条件）。"""
    return success(ProductionService.list_cells(
        page, page_size, batch_no, current_step, allocated_grade
    ))


@router.get("/cells/{cell_code}/trace")
def cell_trace(cell_code: str):
    """单电芯全链路追溯：最终检测 + 全部历史检测 + 绑定与曲线引用。"""
    return success(ProductionService.cell_trace(cell_code))


@router.get("/batches/{batch_no}/quality")
def batch_quality(batch_no: str):
    """批次质量 KPI（来自视图 v_batch_grade_summary）。"""
    return success(ProductionService.batch_quality(batch_no))
