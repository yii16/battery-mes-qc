"""电芯工步曲线数据模型。

字段契约（与 A/C 共同冻结，变更需通知）：
- cell_code / batch_no：与 Vastbase 完全一致；
- bind_id：Vastbase mes_channel_bind_log.bind_id；
- process_type：FORMATION | GRADING（不要写成 FORMING）；
- step_no：工步编号，从 1 开始；
- 单位固定：电压 V、电流 A（充电为正、放电为负）、温度 ℃、时间 s。
"""

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import settings

ProcessType = Literal["FORMATION", "GRADING"]
StepStatus = Literal["PENDING", "RUNNING", "COMPLETED", "ABORTED"]

MAX_POINTS = settings.CURVE_MAX_POINTS
MAX_BATCH_CURVES = 500

CODE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"


class Units(BaseModel):
    """单位声明，固定取值，避免 C 端换算错误。"""

    model_config = ConfigDict(extra="forbid")

    voltage: Literal["V"] = "V"
    current: Literal["A"] = "A"
    temperature: Literal["C"] = "C"
    elapsed: Literal["s"] = "s"


class CurvePoint(BaseModel):
    """单个采样点。"""

    model_config = ConfigDict(extra="forbid")

    elapsed_s: float = Field(ge=0, le=10_000_000, description="相对工步开始的秒数")
    voltage_v: float = Field(ge=0, le=10, description="电压，单位 V")
    current_a: float = Field(
        ge=-5000, le=5000,
        description="电流，单位 A；充电为正，放电为负"
    )
    temperature_c: float = Field(
        ge=-60, le=200,
        description="温度，单位 ℃"
    )


def _validate_points(points):
    if len(points) > MAX_POINTS:
        raise ValueError(
            "采样点数量 %d 超过上限 %d，请拆分为多个工步文档"
            % (len(points), MAX_POINTS)
        )

    previous = None
    for index, point in enumerate(points):
        if previous is not None and point.elapsed_s < previous:
            raise ValueError(
                "第 %d 个采样点 elapsed_s=%s 小于前一个点 %s，时间必须非递减"
                % (index + 1, point.elapsed_s, previous)
            )
        previous = point.elapsed_s
    return points


class CurveCreate(BaseModel):
    """新增一个电芯工步曲线文档。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    cell_code: str = Field(
        min_length=1, max_length=64, pattern=CODE_PATTERN,
        description="电芯条码"
    )
    batch_no: str = Field(
        min_length=1, max_length=64, pattern=CODE_PATTERN,
        description="生产批次号"
    )
    bind_id: int = Field(
        gt=0, description="通道绑定记录 ID，对应 mes_channel_bind_log.bind_id"
    )
    process_type: ProcessType = Field(description="工序：FORMATION / GRADING")
    step_no: int = Field(ge=1, le=9999, description="工步编号")
    step_name: Optional[str] = Field(
        default=None, max_length=64, description="工步名称，如“恒流充电”"
    )
    step_status: StepStatus = Field(
        default="COMPLETED", description="工步状态"
    )
    sampling_interval_ms: int = Field(
        default=1000, ge=10, le=600000,
        description="采样间隔，单位毫秒"
    )
    units: Units = Field(
        default_factory=Units, description="单位声明，固定为 V/A/℃/s"
    )
    points: list[CurvePoint] = Field(
        min_length=1, max_length=MAX_POINTS, description="采样点数组"
    )
    equipment_code: Optional[str] = Field(
        default=None, max_length=32, description="设备/机柜编号"
    )
    operator: Optional[str] = Field(
        default=None, max_length=32, description="操作员账号"
    )

    @field_validator("points")
    @classmethod
    def check_points(cls, points):
        return _validate_points(points)

    @model_validator(mode="after")
    def check_single_point_status(self):
        if len(self.points) == 1 and self.step_status == "COMPLETED":
            raise ValueError(
                "只有 1 个采样点的曲线不能标记为 COMPLETED，请补充采样点"
            )
        return self


class CurveUpdate(BaseModel):
    """修改工步状态或测试元数据；不修改业务唯一键。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    step_name: Optional[str] = Field(default=None, max_length=64)
    step_status: Optional[StepStatus] = None
    sampling_interval_ms: Optional[int] = Field(
        default=None, ge=10, le=600000
    )
    equipment_code: Optional[str] = Field(default=None, max_length=32)
    operator: Optional[str] = Field(default=None, max_length=32)
    points: Optional[list[CurvePoint]] = Field(
        default=None, min_length=1, max_length=MAX_POINTS
    )

    @field_validator("points")
    @classmethod
    def check_points(cls, points):
        if points is None:
            return points
        return _validate_points(points)

    @model_validator(mode="after")
    def check_not_empty(self):
        provided = {
            key: value
            for key, value in self.model_dump(exclude_unset=True).items()
            if value is not None
        }
        if not provided:
            raise ValueError("至少提供一个可更新字段")
        return self


class CurveBatchCreate(BaseModel):
    """批量写入/导入曲线（幂等）。"""

    model_config = ConfigDict(extra="forbid")

    curves: list[CurveCreate] = Field(
        min_length=1, max_length=MAX_BATCH_CURVES
    )
    overwrite: bool = Field(
        default=False,
        description="false：已存在则跳过；true：用本次数据覆盖已有文档"
    )
    register_refs: bool = Field(
        default=True,
        description="是否在写入后自动登记 Vastbase 引用；默认 true"
    )


class ReferenceBatchRegistrationRequest(BaseModel):
    """按 MongoDB 文档 ID 批量登记引用。"""

    model_config = ConfigDict(extra="forbid")

    mongo_doc_ids: list[str] = Field(
        min_length=1, max_length=MAX_BATCH_CURVES,
        description="MongoDB ObjectId 字符串列表，最多 500 条"
    )


class ReferenceRegistrationRequest(BaseModel):
    """把 MongoDB 文档登记到 Vastbase 引用表。"""

    model_config = ConfigDict(extra="forbid")

    mongo_doc_id: str = Field(min_length=1, max_length=64)
    step_name: Optional[str] = Field(default=None, max_length=64)


def ensure_points_payload_size(points: list[CurvePoint]) -> None:
    """防御性检查：16MB 文档上限之外再留余量。"""

    approx = sum(
        80 + len(str(point.elapsed_s)) + len(str(point.voltage_v))
        + len(str(point.current_a)) + len(str(point.temperature_c))
        for point in points
    )
    if approx > 15 * 1024 * 1024:
        raise ValueError(
            "采样点数据约 %d MB，接近 MongoDB 16MB 文档上限，请拆分"
            % (approx // (1024 * 1024))
        )
