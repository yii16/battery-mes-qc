"""统计看板 API（Vastbase）：全部读视图，供 C 的页面与 B 的 AI 模块消费。"""

from typing import Optional

from fastapi import APIRouter, Query

from app.core.responses import success
from app.services.dashboard_service import DashboardService

router = APIRouter(prefix="/api/dashboard", tags=["统计看板"])


@router.get("/summary")
def summary(batch_no: Optional[str] = Query(default=None, max_length=64)):
    """全局/批次 KPI：电芯数、检测数、合格率、不良率、档位分布。"""
    return success(DashboardService.summary(batch_no))


@router.get("/daily")
def daily(limit: int = Query(default=60, ge=1, le=365)):
    """日 × 档位产量汇总（来源：v_daily_production_summary）。"""
    return success({"items": DashboardService.daily(limit)})


@router.get("/cabinets")
def cabinets():
    """机柜利用率（来源：v_cabinet_utilization）。"""
    return success({"items": DashboardService.cabinets()})


@router.get("/defect-list")
def defect_list(limit: int = Query(default=200, ge=1, le=1000)):
    """不良品清单（来源：v_cell_trace，disposal_action <> 'PASS'）。"""
    return success({"items": DashboardService.defect_list(limit)})


@router.get("/ai-material")
def ai_material(batch_no: Optional[str] = Query(default=None, max_length=64)):
    """AI 质量简报输入聚合 JSON（B 的 LLM 模块消费；只读，不修改任何质量判定）。"""
    return success(DashboardService.ai_material(batch_no))
