"""AI 质量简报的请求模型（Pydantic）。

契约要点（与 C 共同冻结，变更需通知）：
- scope：batch（指定批次聚合）| global（全库最终检测聚合），本期不做时间窗口；
- scope=batch 必须带 batch_no，scope=global 不接受 batch_no；
- 响应结构由服务层产出（见 docs/A_给C的AI简报对接说明.md），这里不重复定义。
"""

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.production import CODE_PATTERN

BriefScope = Literal["batch", "global"]


class BriefGenerateRequest(BaseModel):
    """POST /api/ai/quality-report 的请求体。"""

    model_config = ConfigDict(extra="forbid")

    scope: BriefScope = Field(
        description="batch=指定批次聚合；global=全库最终检测聚合"
    )
    batch_no: Optional[str] = Field(
        default=None,
        min_length=2,
        max_length=64,
        pattern=CODE_PATTERN,
        description="scope=batch 时必填；scope=global 时不接受"
    )
    include_suggestions: bool = Field(
        default=True,
        description="false 时提示词不要求操作建议，narrative.actions 返回空数组"
    )
    force_refresh: bool = Field(
        default=False,
        description="true 时跳过缓存，总是重新生成"
    )
    allow_fallback: bool = Field(
        default=True,
        description="false 为严格模式：LLM 不可用或输出不合格时直接返回 503 / 5032"
    )

    @model_validator(mode="after")
    def check_scope(self):
        if self.scope == "batch" and not self.batch_no:
            raise ValueError("scope=batch 时必须提供 batch_no")
        if self.scope == "global" and self.batch_no:
            raise ValueError("scope=global 时不接受 batch_no")
        return self
