"""工艺参数模板模型。

版本管理原则：
- 已创建的模板版本视为不可变（步骤与参数不允许修改）；
- 新版本通过新增文档产生，旧版本保留供历史追溯；
- 同一 (template_code, process_type) 同时只有一个启用版本。
"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ProcessType = Literal["FORMATION", "GRADING"]
StepMode = Literal["CC_CHARGE", "CV_CHARGE", "CC_DISCHARGE", "REST"]

CODE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"


class TemplateStep(BaseModel):
    """模板中的一个工艺工步。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    step_no: int = Field(ge=1, le=9999)
    step_name: str = Field(min_length=1, max_length=64)
    mode: StepMode
    current_a: float = Field(
        ge=-5000, le=5000,
        description="充电为正、放电为负；REST 必须为 0"
    )
    voltage_min_v: float = Field(ge=0, le=10)
    voltage_max_v: float = Field(ge=0, le=10)
    duration_s: Optional[float] = Field(
        default=None, gt=0, le=10_000_000,
        description="计划时长，秒；None 表示由截止条件决定"
    )
    temperature_min_c: float = Field(default=-20, ge=-60, le=200)
    temperature_max_c: float = Field(default=60, ge=-60, le=200)
    sampling_interval_ms: int = Field(default=1000, ge=10, le=600000)

    @model_validator(mode="after")
    def check_consistency(self):
        if self.voltage_min_v > self.voltage_max_v:
            raise ValueError("voltage_min_v 不能大于 voltage_max_v")

        if self.temperature_min_c > self.temperature_max_c:
            raise ValueError("temperature_min_c 不能大于 temperature_max_c")

        if self.mode == "CC_CHARGE" and self.current_a <= 0:
            raise ValueError("CC_CHARGE 的 current_a 必须为正数（充电方向）")

        if self.mode == "CC_DISCHARGE" and self.current_a >= 0:
            raise ValueError("CC_DISCHARGE 的 current_a 必须为负数（放电方向）")

        if self.mode == "REST" and self.current_a != 0:
            raise ValueError("REST 的 current_a 必须为 0")

        return self


class TemplateCreate(BaseModel):
    """创建一个新的模板版本。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    template_code: str = Field(
        min_length=1, max_length=64, pattern=CODE_PATTERN,
        description="模板编号，跨版本保持不变"
    )
    template_name: str = Field(min_length=1, max_length=128)
    model_id: str = Field(
        min_length=1, max_length=32,
        description="对应 base_cell_model.model_id"
    )
    process_type: ProcessType
    version: Optional[int] = Field(
        default=None, ge=1, le=9999,
        description="留空则自动取当前最大版本 +1"
    )
    description: Optional[str] = Field(default=None, max_length=500)
    sampling_interval_ms: int = Field(default=1000, ge=10, le=600000)
    steps: list[TemplateStep] = Field(min_length=1, max_length=100)
    is_active: bool = Field(
        default=False,
        description="创建后是否立即启用；启用会自动停用同编号旧版本"
    )
    effective_from: Optional[datetime] = None

    @field_validator("steps")
    @classmethod
    def check_steps(cls, steps):
        numbers = [step.step_no for step in steps]
        if len(numbers) != len(set(numbers)):
            raise ValueError("steps 中存在重复的 step_no")
        return steps


class TemplateMetadataUpdate(BaseModel):
    """只允许修改展示元数据；步骤和参数不可修改。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    template_name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    description: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def check_not_empty(self):
        if not self.model_dump(exclude_unset=True):
            raise ValueError("至少提供一个可更新字段")
        return self
