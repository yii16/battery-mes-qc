"""基础主数据 API（Vastbase）：型号 / 分选规则 / 批次 / 机柜 / 通道。

统一返回信封与错误码见 docs/B_API契约.md §2；
写接口支持 X-User-Id 请求头，透传 app.user_id 供审计触发器记录操作人。
"""

from typing import Optional

from fastapi import APIRouter, Header, Query

from app.core.responses import success

from app.schemas.production import (
    BatchCreate,
    BatchUpdate,
    ModelCreate,
    ModelUpdate,
    RuleCreate,
    RuleUpdate
)
from app.services.base_data_service import BaseDataService

router = APIRouter(prefix="/api", tags=["基础主数据"])


# ---------------------------------------------------------------------------
# 电芯型号
# ---------------------------------------------------------------------------
@router.get("/models")
def list_models(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200)
):
    """型号分页列表。"""
    return success(BaseDataService.list_models(page, page_size))


@router.get("/models/{model_id}")
def get_model(model_id: str):
    return success(BaseDataService.get_model(model_id))


@router.post("/models", status_code=201)
def create_model(payload: ModelCreate,
                 x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """新增型号；唯一键冲突返回 4009。"""
    return success(BaseDataService.create_model(payload.model_dump(), x_user_id))


@router.put("/models/{model_id}")
def update_model(model_id: str, payload: ModelUpdate,
                 x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    return success(BaseDataService.update_model(model_id, payload.model_dump(exclude_none=True), x_user_id))


@router.delete("/models/{model_id}")
def delete_model(model_id: str,
                 x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """删除型号；被规则/批次引用时返回 4006。"""
    return success(BaseDataService.delete_model(model_id, x_user_id))


# ---------------------------------------------------------------------------
# 分选规则
# ---------------------------------------------------------------------------
@router.get("/rules")
def list_rules(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    model_id: Optional[str] = Query(default=None, max_length=32)
):
    return success(BaseDataService.list_rules(page, page_size, model_id))


@router.get("/rules/{rule_id}")
def get_rule(rule_id: str):
    return success(BaseDataService.get_rule(rule_id))


@router.post("/rules", status_code=201)
def create_rule(payload: RuleCreate,
                x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """新增规则；每型号每档位唯一，冲突返回 4009。"""
    return success(BaseDataService.create_rule(payload.model_dump(), x_user_id))


@router.put("/rules/{rule_id}")
def update_rule(rule_id: str, payload: RuleUpdate,
                x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """修改规则阈值/优先级/启用状态；规则变更将写入审计日志。"""
    return success(BaseDataService.update_rule(rule_id, payload.model_dump(exclude_none=True), x_user_id))


@router.delete("/rules/{rule_id}")
def delete_rule(rule_id: str,
                x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """删除规则；已被检测记录引用时返回 4006（建议改用停用）。"""
    return success(BaseDataService.delete_rule(rule_id, x_user_id))


# ---------------------------------------------------------------------------
# 生产批次
# ---------------------------------------------------------------------------
@router.get("/batches")
def list_batches(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200)
):
    return success(BaseDataService.list_batches(page, page_size))


@router.get("/batches/{batch_no}")
def get_batch(batch_no: str):
    return success(BaseDataService.get_batch(batch_no))


@router.post("/batches", status_code=201)
def create_batch(payload: BatchCreate,
                 x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    return success(BaseDataService.create_batch(payload.model_dump(), x_user_id))


@router.put("/batches/{batch_no}")
def update_batch(batch_no: str, payload: BatchUpdate,
                 x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    return success(BaseDataService.update_batch(batch_no, payload.model_dump(exclude_none=True), x_user_id))


@router.delete("/batches/{batch_no}")
def delete_batch(batch_no: str,
                 x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")):
    """删除批次；批次下仍有工单时返回 4006。"""
    return success(BaseDataService.delete_batch(batch_no, x_user_id))


# ---------------------------------------------------------------------------
# 机柜与通道（只读）
# ---------------------------------------------------------------------------
@router.get("/cabinets")
def list_cabinets(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200)
):
    return success(BaseDataService.list_cabinets(page, page_size))


@router.get("/channels")
def list_channels(
    cabinet_id: Optional[str] = Query(default=None, max_length=32),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200)
):
    return success(BaseDataService.list_channels(cabinet_id, page, page_size))