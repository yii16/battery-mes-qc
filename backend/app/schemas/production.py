"""Vastbase 业务数据模型（主数据 / 工单 / 上架 / 质检）。

字段契约（与 B 的 B_API契约.md §3 共同冻结，变更需通知 A/B/C）：
- cell_code / batch_no / order_no / model_id：与 Vastbase 完全一致；
- process_type：FORMATION | GRADING（不要写成 FORMING）；
- 档位枚举：A | B | C | REJECT（合格 = A/B；C = 降级；REJECT = 报废）；
- 单位固定：容量 Ah、电压 V、内阻 mΩ、K 值 mV/h。
"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

ProcessType = Literal["FORMATION", "GRADING"]
GradeName = Literal["A", "B", "C", "REJECT"]
BatchStatus = Literal["CREATED", "RELEASED", "PROD", "DONE", "CLOSED"]

CODE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"


class ModelCreate(BaseModel):
    """电芯型号新增。"""

    model_config = ConfigDict(extra="forbid")

    model_id: str = Field(min_length=2, max_length=32, pattern=CODE_PATTERN)
    model_name: str = Field(min_length=1, max_length=64)
    nominal_capacity: float = Field(gt=0, le=10000, description="标称容量，Ah")
    nominal_voltage: float = Field(gt=0, le=100, description="标称电压，V")
    charge_cutoff_voltage: float = Field(gt=0, le=100, description="充电截止电压，V")
    discharge_cutoff_volt: float = Field(gt=0, le=100, description="放电截止电压，V")
    max_acir_threshold: float = Field(gt=0, le=1000, description="内阻门限，mΩ")

    @model_validator(mode="after")
    def check_cutoffs(self):
        if self.charge_cutoff_voltage <= self.discharge_cutoff_volt:
            raise ValueError("charge_cutoff_voltage 必须大于 discharge_cutoff_volt")
        return self


class ModelUpdate(BaseModel):
    """电芯型号修改（model_id 不可改）。"""

    model_config = ConfigDict(extra="forbid")

    model_name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    nominal_capacity: Optional[float] = Field(default=None, gt=0, le=10000)
    nominal_voltage: Optional[float] = Field(default=None, gt=0, le=100)
    charge_cutoff_voltage: Optional[float] = Field(default=None, gt=0, le=100)
    discharge_cutoff_volt: Optional[float] = Field(default=None, gt=0, le=100)
    max_acir_threshold: Optional[float] = Field(default=None, gt=0, le=1000)


class RuleCreate(BaseModel):
    """分选规则新增（REJECT 为未命中兜底，不需要建规则行）。"""

    model_config = ConfigDict(extra="forbid")

    rule_id: str = Field(min_length=2, max_length=32, pattern=CODE_PATTERN)
    model_id: str = Field(min_length=2, max_length=32)
    grade_name: Literal["A", "B", "C"] = "A"
    min_capacity: float = Field(ge=0, le=10000, description="容量下限，Ah")
    max_capacity: float = Field(gt=0, le=10000, description="容量上限，Ah")
    max_acir: float = Field(gt=0, le=1000, description="内阻上限，mΩ")
    max_k_value: float = Field(ge=0, le=1000, description="K 值上限，mV/h")
    priority: int = Field(default=100, ge=1, le=9999)
    is_active: bool = True
    effective_from: Optional[datetime] = None
    effective_to: Optional[datetime] = None

    @model_validator(mode="after")
    def check_range(self):
        if self.max_capacity < self.min_capacity:
            raise ValueError("max_capacity 必须大于等于 min_capacity")
        if self.effective_from and self.effective_to \
                and self.effective_to <= self.effective_from:
            raise ValueError("effective_to 必须晚于 effective_from")
        return self


class RuleUpdate(BaseModel):
    """分选规则修改（rule_id/model_id/grade_name 不可改）。"""

    model_config = ConfigDict(extra="forbid")

    min_capacity: Optional[float] = Field(default=None, ge=0, le=10000)
    max_capacity: Optional[float] = Field(default=None, gt=0, le=10000)
    max_acir: Optional[float] = Field(default=None, gt=0, le=1000)
    max_k_value: Optional[float] = Field(default=None, ge=0, le=1000)
    priority: Optional[int] = Field(default=None, ge=1, le=9999)
    is_active: Optional[bool] = None


class BatchCreate(BaseModel):
    """生产批次新增。"""

    model_config = ConfigDict(extra="forbid")

    batch_no: str = Field(min_length=2, max_length=64, pattern=CODE_PATTERN)
    model_id: str = Field(min_length=2, max_length=32)
    planned_quantity: int = Field(gt=0, le=10_000_000)
    planned_start_time: Optional[datetime] = None


class BatchUpdate(BaseModel):
    """生产批次修改（batch_no/model_id 不可改）。"""

    model_config = ConfigDict(extra="forbid")

    planned_quantity: Optional[int] = Field(default=None, gt=0, le=10_000_000)
    batch_status: Optional[BatchStatus] = None
    planned_start_time: Optional[datetime] = None


class OrderCreate(BaseModel):
    """生产工单新增（必须挂在已存在批次下，复合外键校验型号一致）。"""

    model_config = ConfigDict(extra="forbid")

    order_no: str = Field(min_length=2, max_length=64, pattern=CODE_PATTERN)
    batch_no: str = Field(min_length=2, max_length=64)
    model_id: str = Field(min_length=2, max_length=32)
    target_quantity: int = Field(gt=0, le=10_000_000)


class BindCreate(BaseModel):
    """电芯上架绑定。

    生命周期联动（数据库触发器强制逐级 +1）：
    - FORMATION 上架要求电芯处于 INIT，并推进到 FORMATION；
    - GRADING 上架要求电芯处于 AGING，并推进到 GRADING。
    """

    model_config = ConfigDict(extra="forbid")

    cell_code: str = Field(min_length=4, max_length=64, pattern=CODE_PATTERN)
    channel_id: int = Field(gt=0)
    process_type: ProcessType


class InspectionCreate(BaseModel):
    """检测记录录入（同一电芯再次提交即复测：旧记录置 is_final=false，
    新记录取 max(inspection_no)+1，并自动重跑分选）。"""

    model_config = ConfigDict(extra="forbid")

    cell_code: str = Field(min_length=4, max_length=64, pattern=CODE_PATTERN)
    actual_capacity: float = Field(gt=0, le=10000, description="实测容量，Ah")
    ocv1_voltage: float = Field(gt=0, le=10, description="开路电压 1，V")
    ocv2_voltage: float = Field(gt=0, le=10, description="开路电压 2，V")
    acir_value: float = Field(ge=0, le=1000, description="交流内阻，mΩ")
    calculated_k_val: float = Field(ge=0, le=100, description="K 值，mV/h")
