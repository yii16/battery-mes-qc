"""AI 质量简报 API。

统一返回信封：{"code": 200, "msg": "success", "data": ...}

- POST /quality-report 会调用外部模型服务，是同步接口，耗时可到 20 秒以上；
  三种业务结果（OK / FALLBACK / NO_DATA）都用 HTTP 200 表达，由 data.status 区分，
  前端必须先判断 status 再渲染；
- 其余 GET 接口只读，不触发 LLM 调用，不限制角色（与现有查询接口一致）；
- 身份说明：X-User-Id 目前是身份标识而非鉴权（登录模块尚未实现，与全组现状一致），
  角色判断只保证功能正确、口径清晰。
"""

from typing import Dict, Literal, Optional

from fastapi import APIRouter, Depends, Header, Path, Query

from app.ai import llm_client
from app.core.errors import validation_failed
from app.core.responses import success
from app.schemas.ai import BriefGenerateRequest
from app.services import ai_brief_service

router = APIRouter(prefix="/api/ai", tags=["AI 质量简报"])


def _brief_identity(
    x_user_id: Optional[str] = Header(default=None, alias="X-User-Id")
) -> Dict[str, str]:
    """生成简报的身份要求：X-User-Id 必填、用户启用、角色在允许范围内。"""
    identity = ai_brief_service.resolve_identity(x_user_id)
    ai_brief_service.require_brief_role(identity)
    return identity


def _scope_params(
    scope: Literal["batch", "global"] = Query(default="global"),
    batch_no: Optional[str] = Query(default=None, min_length=2, max_length=64)
) -> Dict[str, Optional[str]]:
    """GET 接口的范围参数，组合规则与 POST 一致。"""
    if scope == "batch" and not batch_no:
        raise validation_failed("scope=batch 时必须提供 batch_no")
    if scope == "global" and batch_no:
        raise validation_failed("scope=global 时不接受 batch_no")
    return {"scope": scope, "batch_no": batch_no}


# ---------------------------------------------------------------------------
# 生成
# ---------------------------------------------------------------------------
@router.post("/quality-report")
def generate_brief(
    payload: BriefGenerateRequest,
    identity: Dict[str, str] = Depends(_brief_identity)
):
    """生成 AI 质量简报（批次或全局范围）。

    data.status：OK = 模型输出通过全部校验；FALLBACK = 模型未启用、调用失败或
    输出不合格，已用规则版替代；NO_DATA = 范围内没有最终检测数据。
    allow_fallback=false 时，FALLBACK 改为返回 503 / 5032（NO_DATA 仍为 200）。
    """
    return success(ai_brief_service.QualityBriefService.generate(
        payload.scope,
        payload.batch_no,
        user_id=identity["user_id"],
        role_code=identity["role_code"],
        include_suggestions=payload.include_suggestions,
        force_refresh=payload.force_refresh,
        allow_fallback=payload.allow_fallback
    ))


# ---------------------------------------------------------------------------
# 读取（/latest 必须注册在 /{brief_id} 之前）
# ---------------------------------------------------------------------------
@router.get("/quality-report")
def list_briefs(
    batch_no: Optional[str] = Query(default=None, max_length=64),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100)
):
    """历史简报分页摘要（最新在前），可用 batch_no 过滤。"""
    return success(ai_brief_service.QualityBriefService.list_briefs(
        page, page_size, batch_no
    ))


@router.get("/quality-report/latest")
def latest_brief(params: Dict[str, Optional[str]] = Depends(_scope_params)):
    """取某范围最近一份简报，不触发 LLM 调用；尚未生成过时返回 404 / 4004。"""
    return success(ai_brief_service.QualityBriefService.latest(
        params["scope"], params["batch_no"]
    ))


@router.get("/quality-report/{brief_id}")
def get_brief(
    brief_id: str = Path(
        ..., pattern=ai_brief_service.BRIEF_ID_RE.pattern
    )
):
    """取单份历史简报；编号格式为 QB-YYYYMMDD-8 位十六进制。"""
    return success(ai_brief_service.QualityBriefService.get_brief(brief_id))


# ---------------------------------------------------------------------------
# 结构化分析与状态
# ---------------------------------------------------------------------------
@router.get("/quality-analysis")
def quality_analysis(
    params: Dict[str, Optional[str]] = Depends(_scope_params)
):
    """只返回聚合指标、发现与数据缺口（即送给 LLM 的输入），不调用 LLM、不落库。"""
    return success(ai_brief_service.QualityBriefService.analyze_only(
        params["scope"], params["batch_no"]
    ))


@router.get("/status")
def ai_status(
    probe: int = Query(default=0, ge=0, le=1, description="1 时探测模型服务连通性")
):
    """AI 配置状态；probe=1 时额外探测 {AI_BASE_URL}/models，不返回响应体与密钥。"""
    data = llm_client.describe_configuration()
    if probe:
        data["probe"] = llm_client.probe()
    return success(data)
