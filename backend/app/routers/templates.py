"""工艺参数模板 API。

版本不可变：新增版本用 POST /api/templates；旧版本只能启用/停用或改元数据。
"""

from typing import Literal, Optional

from fastapi import APIRouter, Query

from app.core.errors import not_found
from app.core.responses import success
from app.schemas.template import TemplateCreate, TemplateMetadataUpdate
from app.services.template_service import TemplateService

router = APIRouter(prefix="/api/templates", tags=["工艺模板"])

ProcessType = Literal["FORMATION", "GRADING"]


@router.post("", status_code=201)
def create_template(payload: TemplateCreate):
    """创建模板版本；version 留空时自动递增。"""

    result = TemplateService.create_template(payload.model_dump())
    return success(result, msg=result.pop("message", "success"))


@router.get("")
def list_templates(
    template_code: Optional[str] = Query(default=None, max_length=64),
    model_id: Optional[str] = Query(default=None, max_length=32),
    process_type: Optional[ProcessType] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    latest_only: bool = Query(
        default=False, description="只返回每个模板编号/工序的最新版本"
    ),
    include_steps: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200)
):
    """分页查询模板版本。"""

    data = TemplateService.list_templates(
        template_code=template_code,
        model_id=model_id,
        process_type=process_type,
        is_active=is_active,
        latest_only=latest_only,
        include_steps=include_steps,
        page=page,
        page_size=page_size
    )
    return success(data)


@router.get("/active")
def get_active_template(
    model_id: Optional[str] = Query(default=None, max_length=32),
    process_type: Optional[ProcessType] = Query(default=None),
    template_code: Optional[str] = Query(default=None, max_length=64)
):
    """查询当前启用的模板（曲线生成/追溯使用）。"""

    document = TemplateService.get_active(
        model_id=model_id,
        process_type=process_type,
        template_code=template_code
    )
    if document is None:
        raise not_found(
            "没有找到符合条件的启用模板",
            details={
                "model_id": model_id,
                "process_type": process_type,
                "template_code": template_code
            }
        )
    return success(document)


@router.get("/{template_code}/versions")
def list_versions(
    template_code: str,
    process_type: Optional[ProcessType] = Query(default=None),
    include_steps: bool = Query(default=False)
):
    """查询某模板编号的全部历史版本。"""

    return success(TemplateService.list_versions(
        template_code=template_code,
        process_type=process_type,
        include_steps=include_steps
    ))


@router.get("/{template_code}/versions/{version}")
def get_version(template_code: str, version: int):
    """查询指定模板版本（含步骤）。"""

    return success(TemplateService.get_version(
        template_code=template_code,
        version=version,
        include_steps=True
    ))


@router.patch("/{template_code}/versions/{version}")
def update_metadata(
    template_code: str,
    version: int,
    payload: TemplateMetadataUpdate,
    process_type: Optional[ProcessType] = Query(default=None)
):
    """只允许修改名称/描述；步骤与参数不可修改。"""

    result = TemplateService.update_metadata(
        template_code=template_code,
        version=version,
        update_data=payload.model_dump(exclude_unset=True),
        process_type=process_type
    )
    return success(result, msg=result.pop("message", "success"))


@router.put("/{template_code}/versions/{version}/activate")
def activate_version(
    template_code: str,
    version: int,
    process_type: Optional[ProcessType] = Query(default=None)
):
    """启用该版本，并停用同编号其他版本。"""

    result = TemplateService.activate_version(
        template_code=template_code,
        version=version,
        process_type=process_type
    )
    return success(result, msg=result.pop("message", "success"))


@router.put("/{template_code}/versions/{version}/retire")
def retire_version(
    template_code: str,
    version: int,
    process_type: Optional[ProcessType] = Query(default=None)
):
    """停用该版本（保留历史）。"""

    result = TemplateService.retire_version(
        template_code=template_code,
        version=version,
        process_type=process_type
    )
    return success(result, msg=result.pop("message", "success"))
