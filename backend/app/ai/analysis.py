"""诊断算法（纯函数，不访问数据库）。

输入是 QualityAnalysisService.collect() 产出的 metrics（普通 Python 类型），
输出 findings（带编号、严重度、证据）与 evidence_limits（数据缺口）。
所有数字与异常判定都在这里确定性算好，LLM 只负责把它们组织成文字。

规则编号与设计文档 §10.3 一致（DR-04 环比已随范围收敛取消）。
"""

import math
from decimal import Decimal, ROUND_HALF_UP, localcontext
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.config import settings

SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2, "info": 3}

DEFECT_TYPE_LABELS = {
    "CAPACITY_LOW": "容量偏低",
    "CAPACITY_HIGH": "容量偏高",
    "ACIR_HIGH": "内阻超标",
    "K_HIGH": "K 值超标",
    "COMPLEX_MISMATCH": "复合错位",
    "RULE_MISSING": "型号缺少生效的合格规则",
}

RUN_STATUS_LABELS = {"FAULT": "故障", "MAINTENANCE": "维护中"}


# ----------------------------------------------------------------------
# 数值与格式化
# ----------------------------------------------------------------------
def round_half_up(value: Optional[float], digits: int = 2) -> Optional[float]:
    """四舍五入（远离零方向），与 Vastbase 的 ROUND(numeric, d) 口径一致。"""
    if value is None:
        return None
    quantum = Decimal(1).scaleb(-digits)
    result = Decimal(str(value)).quantize(quantum, rounding=ROUND_HALF_UP)
    result = result + Decimal(0)  # 去掉可能出现的 -0
    return float(result)


def rate_pct(part: int, total: int, digits: int = 2) -> float:
    """百分比 = part / total * 100，整数经 Decimal 相除，避免浮点误差。"""
    if not total:
        return 0.0
    with localcontext() as ctx:
        ctx.prec = 40
        value = Decimal(int(part)) * 100 / Decimal(int(total))
        return round_half_up(value, digits)


def sample_std(total_sum, total_square_sum, count: int) -> Optional[float]:
    """由 SUM(x)、SUM(x*x)、n 推导样本标准差（兼容不支持 STDDEV_SAMP 的旧库）。"""
    if count is None or count < 2 or total_sum is None or total_square_sum is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 50
        number = Decimal(count)
        total = Decimal(total_sum)
        square = Decimal(total_square_sum)
        variance = (square - total * total / number) / (number - 1)
        if variance < 0:
            variance = Decimal(0)
        return float(variance.sqrt())


def fmt(value: Optional[float], digits: int = 2) -> str:
    """标题里的数字：固定小数位后去掉多余的 0（3.02 / 3 / 280.004）。"""
    if value is None:
        return "—"
    text = ("%." + str(digits) + "f") % float(value)
    text = text.rstrip("0").rstrip(".")
    if text in ("", "-0", "-"):
        text = "0"
    return text


def mask_cell_code(cell_code: str) -> str:
    """掩码电芯条码：保留批次前缀，隐去流水号。"""
    parts = str(cell_code).rsplit("-", 1)
    if len(parts) != 2:
        return "****"
    return "%s-******" % parts[0]


# ----------------------------------------------------------------------
# 统计方法
# ----------------------------------------------------------------------
def normal_sf(z: float) -> float:
    """标准正态分布 P(Z > z)。"""
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def proportion_z(k: int, n: int, p0: float) -> Optional[float]:
    """比例 z 分数：(p_i - p_0) / sqrt(p_0 (1 - p_0) / n)。"""
    if not n or p0 <= 0.0 or p0 >= 1.0:
        return None
    std = math.sqrt(p0 * (1.0 - p0) / n)
    if std <= 0.0:
        return None
    return (k / n - p0) / std


def _log_binom_pmf(j: int, n: int, p: float) -> float:
    return (
        math.lgamma(n + 1) - math.lgamma(j + 1) - math.lgamma(n - j + 1)
        + j * math.log(p) + (n - j) * math.log1p(-p)
    )


def _binom_tail(k: int, n: int, p: float) -> float:
    """P(X >= k)：从 k 向右累加（仅在 k 大于均值时调用，尾项单调递减）。"""
    total = 0.0
    log_term = _log_binom_pmf(k, n, p)
    for j in range(k, n + 1):
        total += math.exp(log_term)
        if j >= n:
            break
        log_term += (
            math.log(n - j) - math.log(j + 1)
            + math.log(p) - math.log1p(-p)
        )
        if total > 0.0 and log_term < math.log(total) - 30:
            break
    return min(1.0, total)


def _binom_cdf(k: int, n: int, p: float) -> float:
    """P(X <= k)：从 0 累加到 k（仅在 k 不超过均值时调用，项数有限）。"""
    total = 0.0
    log_term = n * math.log1p(-p)
    for j in range(0, k + 1):
        total += math.exp(log_term)
        if j >= k or j >= n:
            break
        log_term += (
            math.log(n - j) - math.log(j + 1)
            + math.log(p) - math.log1p(-p)
        )
    return min(1.0, total)


def binom_sf(k: int, n: int, p: float) -> float:
    """精确二项分布 P(X >= k)，X ~ B(n, p)。"""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    if k <= n * p:
        return max(0.0, min(1.0, 1.0 - _binom_cdf(k - 1, n, p)))
    return _binom_tail(k, n, p)


def unit_p_value(k: int, n: int, p0: float) -> float:
    """单侧 p 值 P(X >= k | n, p0)。

    期望计数足够大时用带连续性校正的正态近似；小计数场景（如单通道约 80 颗
    电芯、整体不良率约 3%）正态近似在尾部偏差很大，改用精确二项分布。
    """
    mean = n * p0
    if mean >= 20 and n * (1.0 - p0) >= 20:
        std = math.sqrt(n * p0 * (1.0 - p0))
        return normal_sf((k - 0.5 - mean) / std)
    return binom_sf(k, n, p0)


def process_cpk(
    mean: Optional[float], std: Optional[float],
    lsl: Optional[float], usl: Optional[float]
) -> Optional[float]:
    """工序能力指数 Cpk = min((USL - μ), (μ - LSL)) / (3σ)。"""
    values = (mean, std, lsl, usl)
    if any(value is None for value in values):
        return None
    if std <= 0 or usl < lsl:
        return None
    return round_half_up(min(usl - mean, mean - lsl) / (3.0 * std), 2)


def ols_slope(ys: Sequence[float]) -> Optional[float]:
    """以 0..n-1 为自变量的最小二乘斜率。"""
    count = len(ys)
    if count < 2:
        return None
    mean_x = (count - 1) / 2.0
    mean_y = sum(ys) / float(count)
    numerator = sum((index - mean_x) * (y - mean_y) for index, y in enumerate(ys))
    denominator = sum((index - mean_x) ** 2 for index in range(count))
    if denominator <= 0:
        return None
    return numerator / denominator


def pearson(xs: Sequence[float], ys: Sequence[float]) -> Optional[float]:
    """皮尔逊相关系数；样本不足或某一方无波动时返回 None。"""
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    count = len(pairs)
    if count < 3:
        return None
    mean_x = sum(pair[0] for pair in pairs) / float(count)
    mean_y = sum(pair[1] for pair in pairs) / float(count)
    numerator = sum((pair[0] - mean_x) * (pair[1] - mean_y) for pair in pairs)
    sum_xx = sum((pair[0] - mean_x) ** 2 for pair in pairs)
    sum_yy = sum((pair[1] - mean_y) ** 2 for pair in pairs)
    if sum_xx <= 0 or sum_yy <= 0:
        return None
    coefficient = numerator / math.sqrt(sum_xx * sum_yy)
    return max(-1.0, min(1.0, coefficient))


def fisher_z_p_value(coefficient: Optional[float], n: int) -> Optional[float]:
    """相关系数显著性的双侧 p 值：Fisher z 变换 + 标准正态近似。"""
    if coefficient is None or n < 4:
        return None
    if abs(coefficient) >= 1.0:
        return 0.0
    z_score = math.atanh(coefficient) * math.sqrt(n - 3)
    return round_half_up(math.erfc(abs(z_score) / math.sqrt(2.0)), 6)


def median(values: Sequence[float]) -> Optional[float]:
    ordered = sorted(values)
    count = len(ordered)
    if count == 0:
        return None
    middle = count // 2
    if count % 2:
        return float(ordered[middle])
    return (ordered[middle - 1] + ordered[middle]) / 2.0


# 修正 z 分数的判定阈值（Iglewicz–Hoaglin 常用 3.5）
MODIFIED_Z_THRESHOLD = 3.5


def modified_z_scores(values: Sequence[float]) -> List[Optional[float]]:
    """基于中位数与 MAD 的稳健 z 分数：M = 0.6745 (x - 中位数) / MAD。

    普通 z 分数在样本很少时会被离群值自身抬高：10 台机柜里只有 1 台异常时，
    z 的上限是 (n-1)/sqrt(n) ≈ 2.85，永远达不到 3。
    超过一半的值相同时 MAD 为 0，改用平均绝对偏差（×1.253314）作尺度。
    """
    count = len(values)
    if count < 3:
        return [None] * count
    middle = median(values)
    deviations = sorted(abs(float(value) - middle) for value in values)
    scale = median(deviations)
    if scale == 0:
        scale = sum(deviations) / float(count) * 1.253314
    if scale <= 0:
        return [None] * count
    return [
        0.6745 * (float(value) - middle) / scale for value in values
    ]


# ----------------------------------------------------------------------
# 诊断选项
# ----------------------------------------------------------------------
class AnalysisOptions:
    """诊断阈值；默认值取自配置，测试可显式传入。"""

    def __init__(
        self,
        target_min: float = 1.0,
        target_max: float = 3.0,
        tolerance_pp: float = 0.5,
        critical_defect_pct: float = 5.0,
        z_threshold: float = 3.0,
        high_z_threshold: float = 4.0,
        min_sample: int = 30,
        corr_min_pairs: int = 8,
        corr_alpha: float = 0.05,
        corr_effect: float = 0.3,
        top_n: int = 10,
        dominant_share_pct: float = 60.0,
        trend_min_points: int = 5,
        trend_change_pp: float = 1.0,
        trend_min_daily_qty: int = 30,
        channel_cluster_size: int = 3,
        mask_cell_codes: bool = False
    ) -> None:
        self.target_min = target_min
        self.target_max = target_max
        self.tolerance_pp = tolerance_pp
        self.critical_defect_pct = critical_defect_pct
        self.z_threshold = z_threshold
        self.high_z_threshold = high_z_threshold
        self.min_sample = min_sample
        self.corr_min_pairs = corr_min_pairs
        self.corr_alpha = corr_alpha
        self.corr_effect = corr_effect
        self.top_n = top_n
        self.dominant_share_pct = dominant_share_pct
        self.trend_min_points = trend_min_points
        self.trend_change_pp = trend_change_pp
        self.trend_min_daily_qty = trend_min_daily_qty
        self.channel_cluster_size = channel_cluster_size
        self.mask_cell_codes = mask_cell_codes

    @classmethod
    def from_settings(cls) -> "AnalysisOptions":
        target_min, target_max = settings.AI_ANALYSIS_TARGET_DEFECT_PCT
        return cls(
            target_min=target_min,
            target_max=target_max,
            tolerance_pp=settings.AI_ANALYSIS_TARGET_TOLERANCE_PP,
            z_threshold=settings.AI_ANALYSIS_Z_THRESHOLD,
            min_sample=settings.AI_ANALYSIS_MIN_SAMPLE,
            corr_min_pairs=settings.AI_ANALYSIS_CORR_MIN_PAIRS,
            top_n=settings.AI_ANALYSIS_TOP_N,
            mask_cell_codes=settings.AI_MASK_CELL_CODES
        )

    def as_meta(self) -> Dict[str, Any]:
        """写入上下文 meta 的阈值说明（模型引用阈值时数字可溯源）。"""
        return {
            "target_defect_rate_pct": [self.target_min, self.target_max],
            "tolerance_pp": self.tolerance_pp,
            "z_threshold": self.z_threshold,
            "min_sample": self.min_sample,
            "corr_min_pairs": self.corr_min_pairs,
            "top_n": self.top_n
        }


# ----------------------------------------------------------------------
# 发现与数据缺口的构造
# ----------------------------------------------------------------------
def _finding(
    category: str, severity: str, title: str,
    evidence: Dict[str, Any], metric_refs: List[str]
) -> Dict[str, Any]:
    return {
        "id": None,
        "category": category,
        "severity": severity,
        "title": title,
        "evidence": evidence,
        "metric_refs": metric_refs
    }


def _limit(code: str, detail: str) -> Dict[str, Any]:
    return {"code": code, "detail": detail}


def _sort_and_number(findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按严重度排序（同级保持规则顺序）并依次编号 F-01、F-02……"""
    ordered = sorted(
        enumerate(findings),
        key=lambda item: (SEVERITY_RANK.get(item[1]["severity"], 9), item[0])
    )
    result = []
    for index, (_position, finding) in enumerate(ordered, start=1):
        finding["id"] = "F-%02d" % index
        result.append(finding)
    return result


# ----------------------------------------------------------------------
# 设备维度的显著性标注（DR-06 / DR-07 / DR-09 的共用计算）
# ----------------------------------------------------------------------
def _capacity_reference(
    metrics: Dict[str, Any]
) -> Optional[Tuple[float, float]]:
    """容量参照（整体均值, 标准差）：仅在范围内只有单一型号时有意义。"""
    models = (metrics.get("measurement") or {}).get("models") or []
    if len(models) != 1:
        return None
    capacity = models[0].get("capacity_ah") or {}
    if capacity.get("avg") is None or not capacity.get("std"):
        return None
    return float(capacity["avg"]), float(capacity["std"])


def _capacity_z(
    average: Any, tested: int, reference: Tuple[float, float], min_sample: int
) -> Optional[float]:
    """DR-07：均值 z 分数 (x̄ - μ) / (σ / √n)；样本不足时返回 None。"""
    if tested < min_sample or average is None:
        return None
    return (float(average) - reference[0]) / (reference[1] / math.sqrt(tested))


def _annotate_unit(
    unit: Dict[str, Any], p0: float, options: AnalysisOptions,
    unit_alpha: float
) -> None:
    tested = int(unit.get("tested") or 0)
    unqualified = int(unit.get("unqualified") or 0)
    unit["defect_rate_pct"] = rate_pct(unqualified, tested) if tested else 0.0
    z_score = proportion_z(unqualified, tested, p0) if tested else None
    unit["z"] = round_half_up(z_score, 2) if z_score is not None else None
    p_value = unit_p_value(unqualified, tested, p0) if tested else 1.0
    unit["p_value"] = round_half_up(p_value, 8)
    # z 达标且通过多重比较校正（Bonferroni：族错误率 / 检验单元数）才算显著
    unit["flagged"] = bool(
        tested >= options.min_sample
        and z_score is not None
        and z_score >= options.z_threshold
        and p_value <= unit_alpha
    )


def annotate_equipment(metrics: Dict[str, Any], options: AnalysisOptions) -> None:
    """给机柜、机柜×批次、通道补 z 分数、p 值与显著标记（原地修改）。"""
    equipment = metrics.setdefault("equipment", {})
    kpi = metrics.get("kpi") or {}
    inspected = int(kpi.get("inspected_count") or 0)
    unqualified = int(kpi.get("unqualified_count") or 0)
    p0 = unqualified / float(inspected) if inspected > 0 else 0.0
    family_alpha = normal_sf(options.z_threshold)

    cabinets = [
        cabinet for cabinet in equipment.get("cabinets") or []
        if int(cabinet.get("tested") or 0) >= options.min_sample
    ]
    cabinet_alpha = family_alpha / len(cabinets) if cabinets else 0.0
    for cabinet in equipment.get("cabinets") or []:
        _annotate_unit(cabinet, p0, options, cabinet_alpha)
        for row in (cabinet.get("by_batch") or {}).values():
            _annotate_unit(row, p0, options, cabinet_alpha)

    channels = equipment.get("channels") or []
    tested_channels = [
        channel for channel in channels
        if int(channel.get("tested") or 0) >= options.min_sample
    ]
    channel_alpha = family_alpha / len(tested_channels) if tested_channels else 0.0
    for channel in channels:
        _annotate_unit(channel, p0, options, channel_alpha)

    # DR-07：机柜平均容量相对整体均值的 z 分数（仅在范围内只有单一型号时有意义）
    reference = _capacity_reference(metrics)
    for cabinet in equipment.get("cabinets") or []:
        capacity_z = None
        if reference:
            capacity_z = _capacity_z(
                cabinet.get("avg_capacity_ah"),
                int(cabinet.get("tested") or 0),
                reference, options.min_sample
            )
        cabinet["capacity_z"] = (
            round_half_up(capacity_z, 2) if capacity_z is not None else None
        )


def trim_equipment(metrics: Dict[str, Any], top_n: int) -> None:
    """通道明细只保留 z 分数最高的前 top_n 条，其余汇总为计数（原地修改）。"""
    equipment = metrics.setdefault("equipment", {})
    channels = equipment.get("channels") or []
    equipment["channel_summary"] = {
        "channel_count": len(channels),
        "tested_channels": sum(
            1 for channel in channels if int(channel.get("tested") or 0) > 0
        ),
        "anomaly_count": sum(1 for channel in channels if channel.get("flagged"))
    }
    ordered = sorted(
        channels,
        key=lambda channel: (
            1 if channel.get("flagged") else 0,
            float(channel.get("z") or 0.0)
        ),
        reverse=True
    )
    equipment["channels"] = ordered[: max(top_n, 0)]
    equipment["cabinet_count"] = len(equipment.get("cabinets") or [])


# ----------------------------------------------------------------------
# 诊断规则
# ----------------------------------------------------------------------
def _defect_level(kpi: Dict[str, Any], options: AnalysisOptions) -> List[Dict[str, Any]]:
    """DR-01 不良率水平。"""
    defect = float(kpi.get("defect_rate_pct") or 0.0)
    reject = float(kpi.get("reject_rate_pct") or 0.0)
    low, high, tolerance = options.target_min, options.target_max, options.tolerance_pp
    band = "%s%%~%s%%" % (fmt(low), fmt(high))
    evidence = {
        "defect_rate_pct": defect,
        "reject_rate_pct": reject,
        "target_pct": [low, high]
    }
    refs = ["kpi.defect_rate_pct"]

    if defect > high + tolerance:
        severe = defect > high + 2 * tolerance or defect > options.critical_defect_pct
        return [_finding(
            "DEFECT_LEVEL", "high" if severe else "medium",
            "不良率 %s%%，超出目标区间 %s 的上限" % (fmt(defect), band),
            evidence, refs
        )]
    if defect < low - tolerance:
        return [_finding(
            "DEFECT_LEVEL", "low",
            "不良率 %s%%，低于目标区间 %s 的下限，请核对数据或规则配置"
            % (fmt(defect), band),
            evidence, refs
        )]

    if defect >= high - tolerance:
        position = "上沿"
    elif defect <= low + tolerance:
        position = "下沿"
    else:
        position = "区间内"
    return [_finding(
        "DEFECT_LEVEL", "info",
        "不良率 %s%%，位于目标区间 %s 的%s" % (fmt(defect), band, position),
        evidence, refs
    )]


def _defect_type(
    metrics: Dict[str, Any], options: AnalysisOptions
) -> List[Dict[str, Any]]:
    """DR-02 主导不良类型。"""
    types = metrics.get("defect_types") or {}
    total = int(types.get("unqualified_total") or 0)
    primary = types.get("primary") or {}
    if total <= 0 or not primary:
        return []

    top_type, top_count = max(primary.items(), key=lambda item: (item[1], item[0]))
    top_count = int(top_count)
    if top_count <= 0:
        return []
    share = rate_pct(top_count, total)
    label = DEFECT_TYPE_LABELS.get(top_type, top_type)
    evidence = {
        "primary_type": top_type,
        "count": top_count,
        "share_pct": share,
        "unqualified_count": total
    }
    refs = ["metrics.defect_types.primary"]
    if share >= options.dominant_share_pct:
        return [_finding(
            "DEFECT_TYPE", "medium",
            "%s是最主要的不良类型，占不良数的 %s%%（%d/%d）"
            % (label, fmt(share), top_count, total),
            evidence, refs
        )]
    return [_finding(
        "DEFECT_TYPE", "info",
        "不良类型分布分散，占比最高的是%s（%s%%）" % (label, fmt(share)),
        evidence, refs
    )]


def _capability(
    metrics: Dict[str, Any], options: AnalysisOptions
) -> List[Dict[str, Any]]:
    """DR-03 容量工序能力（按型号）。"""
    result = []
    for model in (metrics.get("measurement") or {}).get("models") or []:
        capacity = model.get("capacity_ah") or {}
        cpk = capacity.get("cpk")
        if cpk is None:
            continue
        thresholds = {"serious_below": 0.67, "insufficient_below": 1.0}
        evidence = {
            "model_id": model.get("model_id"),
            "cpk": cpk,
            "avg_capacity_ah": capacity.get("avg"),
            "std_capacity_ah": capacity.get("std"),
            "lsl_ah": capacity.get("lsl"),
            "usl_ah": capacity.get("usl"),
            "thresholds": thresholds
        }
        if cpk < thresholds["serious_below"]:
            severity, tail = "high", "工艺能力严重不足"
        elif cpk < thresholds["insufficient_below"]:
            severity, tail = "medium", "工艺能力不足"
        elif cpk < 1.33:
            severity, tail = "info", "工艺能力尚可"
        else:
            continue
        result.append(_finding(
            "CAPABILITY", severity,
            "型号 %s 的容量工序能力指数 Cpk=%s，%s"
            % (model.get("model_id"), fmt(cpk), tail),
            evidence, ["metrics.measurement.models"]
        ))
    return result


def _trend(metrics: Dict[str, Any], options: AnalysisOptions) -> List[Dict[str, Any]]:
    """DR-05 日不良率趋势（最小二乘斜率）。"""
    trend = metrics.get("trend") or {}
    points = [
        (str(day.get("date")), float(day.get("defect_rate_pct") or 0.0))
        for day in trend.get("daily") or []
        if int(day.get("qty") or 0) >= options.trend_min_daily_qty
    ]
    if len(points) < options.trend_min_points:
        return []

    values = [point[1] for point in points]
    slope = ols_slope(values)
    if slope is None:
        return []
    change = slope * (len(values) - 1)
    evidence = {
        "slope_pp_per_day": round_half_up(slope, 4),
        "change_pp": round_half_up(abs(change), 2),
        "days": len(values),
        "first_date": points[0][0],
        "last_date": points[-1][0]
    }
    refs = ["metrics.trend.daily"]
    if change >= options.trend_change_pp:
        return [_finding(
            "TREND", "low",
            "近 %d 天日不良率呈上升趋势，累计上升约 %s 个百分点"
            % (len(values), fmt(change)),
            evidence, refs
        )]
    if -change >= options.trend_change_pp:
        return [_finding(
            "TREND", "info",
            "近 %d 天日不良率呈下降趋势，累计下降约 %s 个百分点"
            % (len(values), fmt(-change)),
            evidence, refs
        )]
    return []


def _equipment(
    metrics: Dict[str, Any], options: AnalysisOptions
) -> List[Dict[str, Any]]:
    """DR-06 机柜不良率异常、DR-07 机柜容量偏移、DR-09 通道不良率异常。"""
    equipment = metrics.get("equipment") or {}
    result: List[Dict[str, Any]] = []
    anomaly_groups = 0

    for cabinet in equipment.get("cabinets") or []:
        code = cabinet.get("cabinet_code")
        tested = int(cabinet.get("tested") or 0)
        unqualified = int(cabinet.get("unqualified") or 0)
        if cabinet.get("flagged"):
            anomaly_groups += 1
            z_score = float(cabinet.get("z") or 0.0)
            severity = "high" if z_score >= options.high_z_threshold else "medium"
            result.append(_finding(
                "CABINET", severity,
                "机柜 %s 不良率 %s%% 显著偏高（%d/%d，z=%s）"
                % (code, fmt(cabinet.get("defect_rate_pct")), unqualified, tested,
                   fmt(z_score)),
                {
                    "cabinet_code": code, "tested": tested,
                    "unqualified": unqualified,
                    "defect_rate_pct": cabinet.get("defect_rate_pct"),
                    "z": cabinet.get("z"), "p_value": cabinet.get("p_value")
                },
                ["metrics.equipment.cabinets"]
            ))

        capacity_z = cabinet.get("capacity_z")
        if capacity_z is not None and abs(float(capacity_z)) >= options.z_threshold:
            anomaly_groups += 1
            capacity_z = float(capacity_z)
            direction = "偏低" if capacity_z < 0 else "偏高"
            result.append(_finding(
                "CABINET", "medium",
                "机柜 %s 平均容量%s（%s Ah，z=%s）"
                % (code, direction,
                   fmt(cabinet.get("avg_capacity_ah"), 3), fmt(capacity_z)),
                {
                    "cabinet_code": code, "tested": tested,
                    "avg_capacity_ah": cabinet.get("avg_capacity_ah"),
                    "capacity_z": cabinet.get("capacity_z")
                },
                ["metrics.equipment.cabinets"]
            ))

    clusters: Dict[str, List[Dict[str, Any]]] = {}
    for channel in equipment.get("channels") or []:
        if channel.get("flagged"):
            clusters.setdefault(str(channel.get("cabinet_code")), []).append(channel)

    singles: List[Dict[str, Any]] = []
    for code in sorted(clusters):
        items = clusters[code]
        if len(items) >= options.channel_cluster_size:
            anomaly_groups += 1
            result.append(_finding(
                "CHANNEL", "medium",
                "机柜 %s 有 %d 个通道的不良率显著偏高" % (code, len(items)),
                {
                    "cabinet_code": code, "channel_count": len(items),
                    "channels": [
                        item.get("channel_index") for item in items[:options.top_n]
                    ]
                },
                ["metrics.equipment.channels"]
            ))
        else:
            singles.extend(items)

    if singles:
        anomaly_groups += 1
        sample = singles[:5]
        result.append(_finding(
            "CHANNEL", "low",
            "%d 个通道的不良率显著偏高：%s" % (
                len(singles),
                "、".join(
                    "%s#%d" % (item.get("cabinet_code"), item.get("channel_index"))
                    for item in sample
                )
            ),
            {
                "channel_count": len(singles),
                "channels": [
                    {
                        "cabinet_code": item.get("cabinet_code"),
                        "channel_index": item.get("channel_index"),
                        "tested": item.get("tested"),
                        "unqualified": item.get("unqualified"),
                        "z": item.get("z")
                    }
                    for item in sample
                ]
            },
            ["metrics.equipment.channels"]
        ))

    cabinets_tested = sum(
        1 for cabinet in equipment.get("cabinets") or []
        if int(cabinet.get("tested") or 0) > 0
    )
    if anomaly_groups == 0 and cabinets_tested:
        result.append(_finding(
            "EQUIPMENT_NORMAL", "info",
            "未发现机柜或通道级的显著不良率异常（已做多重比较校正）",
            {
                "cabinets_tested": cabinets_tested,
                "channels_tested": sum(
                    1 for channel in equipment.get("channels") or []
                    if int(channel.get("tested") or 0) > 0
                ),
                "z_threshold": options.z_threshold
            },
            ["metrics.equipment.cabinets", "metrics.equipment.channels"]
        ))
    return result


def _persistence(
    metrics: Dict[str, Any], options: AnalysisOptions
) -> List[Dict[str, Any]]:
    """DR-08 跨批次持续性：同一机柜在相邻批次均触发 DR-06（不良率）或 DR-07（容量偏移）。"""
    order = [
        str(item.get("batch_no"))
        for item in (metrics.get("scope") or {}).get("batches") or []
    ]
    if len(order) < 2:
        return []

    reference = _capacity_reference(metrics)
    result = []
    for cabinet in (metrics.get("equipment") or {}).get("cabinets") or []:
        by_batch = cabinet.get("by_batch") or {}
        # 每个批次触发了哪些规则
        reasons: Dict[str, List[str]] = {}
        for batch_no in order:
            slot = by_batch.get(batch_no) or {}
            names = []
            if slot.get("flagged"):
                names.append("不良率偏高")
            capacity_z = None
            if reference:
                capacity_z = _capacity_z(
                    slot.get("avg_capacity_ah"),
                    int(slot.get("tested") or 0),
                    reference, options.min_sample
                )
            if capacity_z is not None and abs(capacity_z) >= options.z_threshold:
                names.append("平均容量偏移")
            reasons[batch_no] = names
        for index in range(len(order) - 1):
            current, following = order[index], order[index + 1]
            if not (reasons[current] and reasons[following]):
                continue
            only_defect_rate = all(
                reasons[name] == ["不良率偏高"]
                for name in (current, following)
            )
            if only_defect_rate:
                title = "机柜 %s 在相邻批次 %s、%s 的不良率均显著偏高" % (
                    cabinet.get("cabinet_code"), current, following
                )
            else:
                title = (
                    "机柜 %s 在相邻批次 %s、%s 均出现显著异常（%s：%s；%s：%s）"
                    % (cabinet.get("cabinet_code"), current, following,
                       current, "、".join(reasons[current]),
                       following, "、".join(reasons[following]))
                )
            result.append(_finding(
                "BATCH_PERSISTENCE", "high", title,
                {
                    "cabinet_code": cabinet.get("cabinet_code"),
                    "batches": [current, following],
                    "triggers": {current: reasons[current],
                                 following: reasons[following]},
                    "defect_rate_pct": [
                        (by_batch.get(current) or {}).get("defect_rate_pct"),
                        (by_batch.get(following) or {}).get("defect_rate_pct")
                    ]
                },
                ["metrics.equipment.cabinets"]
            ))
            break
    return result


def _channel_status(metrics: Dict[str, Any]) -> List[Dict[str, Any]]:
    """DR-10 通道状态与机柜运行状态。"""
    cabinets = (metrics.get("equipment") or {}).get("cabinets") or []
    result: List[Dict[str, Any]] = []
    disabled: List[Tuple[Dict[str, Any], int]] = []

    for cabinet in cabinets:
        total = int(cabinet.get("total_channels") or 0)
        active = int(cabinet.get("active_channels") or 0)
        gap = max(total - active, 0)
        if gap > 0:
            disabled.append((cabinet, gap))
        run_status = cabinet.get("run_status")
        if run_status in RUN_STATUS_LABELS and len(result) < 5:
            result.append(_finding(
                "CHANNEL_STATUS", "medium",
                "机柜 %s 运行状态为%s（%s），请确认是否影响在测电芯"
                % (cabinet.get("cabinet_code"), RUN_STATUS_LABELS[run_status],
                   run_status),
                {
                    "cabinet_code": cabinet.get("cabinet_code"),
                    "run_status": run_status
                },
                ["metrics.equipment.cabinets"]
            ))

    if not disabled:
        return result

    refs = ["metrics.equipment.cabinets"]
    if len(disabled) <= 3:
        for cabinet, gap in disabled:
            total = int(cabinet.get("total_channels") or 0)
            result.append(_finding(
                "CHANNEL_STATUS", "low",
                "机柜 %s 有 %d 个通道停用（可用 %d/%d，停用率 %s%%）"
                % (cabinet.get("cabinet_code"), gap,
                   int(cabinet.get("active_channels") or 0), total,
                   fmt(rate_pct(gap, total))),
                {
                    "cabinet_code": cabinet.get("cabinet_code"),
                    "disabled_channels": gap,
                    "active_channels": cabinet.get("active_channels"),
                    "total_channels": total,
                    "disabled_rate_pct": rate_pct(gap, total)
                },
                refs
            ))
        return result

    total_gap = sum(gap for _cabinet, gap in disabled)
    result.append(_finding(
        "CHANNEL_STATUS", "low",
        "%d 台机柜共 %d 个通道停用，请按检修计划处理"
        % (len(disabled), total_gap),
        {
            "cabinet_count": len(disabled),
            "disabled_channels": total_gap,
            "cabinets": [
                {
                    "cabinet_code": cabinet.get("cabinet_code"),
                    "disabled_channels": gap
                }
                for cabinet, gap in disabled[:10]
            ]
        },
        refs
    ))
    return result


def _retest(
    metrics: Dict[str, Any], options: AnalysisOptions
) -> List[Dict[str, Any]]:
    """DR-11 复测情况。"""
    retest = metrics.get("retest") or {}
    cells = int(retest.get("retest_cells") or 0)
    if cells <= 0:
        return []

    inspected = int((metrics.get("kpi") or {}).get("inspected_count") or 0)
    # 复测率通常很小（十万分之一量级），保留 3 位小数避免显示成 0%
    retest_rate = rate_pct(cells, inspected, 3)
    result = [_finding(
        "RETEST", "info",
        "共 %d 颗电芯经过复测（复测率 %s%%）" % (cells, fmt(retest_rate, 3)),
        {
            "retest_cells": cells,
            "retest_rate_pct": retest_rate
        },
        ["metrics.retest"]
    )]

    downgraded = int(retest.get("downgraded_after_retest") or 0)
    if downgraded > 0:
        changes = [
            change for change in retest.get("changes") or []
            if change.get("first_grade") in ("A", "B")
            and change.get("final_grade") not in ("A", "B")
        ]
        names = []
        for change in changes[:3]:
            cell_code = change.get("cell_code")
            if options.mask_cell_codes:
                cell_code = mask_cell_code(cell_code)
            names.append("%s（%s→%s）" % (
                cell_code, change.get("first_grade"), change.get("final_grade")
            ))
        result.append(_finding(
            "RETEST", "low",
            "%d 颗电芯复测后由合格降为不合格：%s" % (downgraded, "、".join(names)),
            {
                "downgraded_after_retest": downgraded,
                "changes": [
                    {
                        "cell_code": (
                            mask_cell_code(change.get("cell_code"))
                            if options.mask_cell_codes else change.get("cell_code")
                        ),
                        "first_grade": change.get("first_grade"),
                        "final_grade": change.get("final_grade")
                    }
                    for change in changes[:5]
                ]
            },
            ["metrics.retest.changes"]
        ))
    return result


def _temperature(
    metrics: Dict[str, Any], options: AnalysisOptions
) -> List[Dict[str, Any]]:
    """DR-12 温度相关性、DR-13 机柜温度异常。"""
    evidence_block = metrics.get("temperature_evidence") or {}
    if evidence_block.get("status") not in ("ok", "sampled"):
        return []

    result: List[Dict[str, Any]] = []
    correlation = evidence_block.get("correlation") or {}
    coefficient = correlation.get("coefficient")
    pairs = int(correlation.get("n") or 0)
    if coefficient is not None and pairs >= options.corr_min_pairs:
        significant = bool(correlation.get("significant"))
        refs = ["metrics.temperature_evidence.correlation"]
        if significant and abs(float(coefficient)) >= options.corr_effect:
            direction = "负" if coefficient < 0 else "正"
            result.append(_finding(
                "TEMPERATURE_CORRELATION", "medium",
                "机柜平均温度与平均容量呈显著%s相关（r=%s，n=%d）"
                % (direction, fmt(coefficient), pairs),
                {
                    "coefficient": coefficient, "n": pairs,
                    "p_value": correlation.get("p_value"),
                    "significant": significant
                },
                refs
            ))
        else:
            result.append(_finding(
                "TEMPERATURE_CORRELATION", "info",
                "未发现机柜温度与平均容量的显著相关（r=%s，n=%d）"
                % (fmt(coefficient), pairs),
                {
                    "coefficient": coefficient, "n": pairs,
                    "p_value": correlation.get("p_value"),
                    "significant": significant
                },
                refs
            ))

    # DR-13 机柜超温：按各工步自己的工艺上限判定（证据采集阶段已逐工步比较）
    cabinets = evidence_block.get("cabinets") or []
    for cabinet in cabinets:
        over_steps = int(cabinet.get("over_temp_steps") or 0)
        hot_step = cabinet.get("hot_step") or {}
        if over_steps <= 0 or not hot_step:
            continue
        result.append(_finding(
            "TEMPERATURE_CORRELATION", "medium",
            "机柜 %s 有 %d 个工步的曲线最高温度 %s℃，超过工艺上限 %s℃"
            % (cabinet.get("cabinet_code"), over_steps,
               fmt(hot_step.get("temp_max_c")), fmt(hot_step.get("limit_c"))),
            {
                "cabinet_code": cabinet.get("cabinet_code"),
                "over_temp_steps": over_steps,
                "step": "%s-%s" % (hot_step.get("process_type"),
                                   hot_step.get("step_no")),
                "temp_max_c": hot_step.get("temp_max_c"),
                "limit_c": hot_step.get("limit_c")
            },
            ["metrics.temperature_evidence.cabinets"]
        ))

    # DR-13 机柜平均温度离群：稳健 z 分数（中位数 + MAD）
    with_temperature = [
        cabinet for cabinet in cabinets if cabinet.get("temp_avg_c") is not None
    ]
    scores = modified_z_scores(
        [float(cabinet["temp_avg_c"]) for cabinet in with_temperature]
    )
    for cabinet, score in zip(with_temperature, scores):
        if score is None or score < MODIFIED_Z_THRESHOLD:
            continue
        result.append(_finding(
            "TEMPERATURE_CORRELATION", "medium",
            "机柜 %s 平均温度 %s℃ 明显高于其他机柜（z=%s）"
            % (cabinet.get("cabinet_code"),
               fmt(cabinet.get("temp_avg_c")),
               fmt(round_half_up(score, 1), 1)),
            {
                "cabinet_code": cabinet.get("cabinet_code"),
                "temp_avg_c": cabinet.get("temp_avg_c"),
                "z": round_half_up(score, 1),
                "cabinet_count": len(with_temperature)
            },
            ["metrics.temperature_evidence.cabinets"]
        ))
    return result


def _data_quality(metrics: Dict[str, Any]) -> List[Dict[str, Any]]:
    """DR-14 数据质量。"""
    quality = metrics.get("data_quality") or {}
    result: List[Dict[str, Any]] = []

    pending = int(quality.get("pending_rows") or 0)
    if pending > 0:
        result.append(_finding(
            "DATA_QUALITY", "high",
            "存在 %d 条档位仍为 PENDING 的最终检测记录（分选未完成），请检查" % pending,
            {"pending_rows": pending},
            ["metrics.data_quality.pending_rows"]
        ))

    inconsistent = int(quality.get("inconsistent_rows") or 0)
    if inconsistent > 0:
        result.append(_finding(
            "DATA_QUALITY", "high",
            "%d 条最终检测的合格标志与档位不一致，请核对分选结果" % inconsistent,
            {"inconsistent_rows": inconsistent},
            ["metrics.data_quality.inconsistent_rows"]
        ))

    missing = quality.get("models_without_qualified_rule") or []
    if missing:
        result.append(_finding(
            "DATA_QUALITY", "high",
            "型号 %s 没有生效的 A/B 档分选规则，这些电芯的不良类型无法归类"
            % "、".join(str(item) for item in missing),
            {"models_without_qualified_rule": list(missing)},
            ["metrics.data_quality.models_without_qualified_rule"]
        ))
    return result


def _limits_from_metrics(metrics: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把采集阶段记录的数据缺口（code + detail）透传为 evidence_limits。"""
    limits: List[Dict[str, Any]] = []
    scope = metrics.get("scope") or {}
    batches = scope.get("batches") or []
    if len(batches) <= 1:
        limits.append(_limit(
            "SINGLE_BATCH",
            "仅 %d 个批次有检测数据，无法评估异常的跨批次持续性"
            % len(batches)
        ))

    evidence_block = metrics.get("temperature_evidence") or {}
    code = evidence_block.get("limit_code")
    detail = evidence_block.get("detail")
    if code and detail:
        limits.append(_limit(code, detail))
    return limits


# ----------------------------------------------------------------------
# 主入口
# ----------------------------------------------------------------------
def analyze(
    metrics: Dict[str, Any], options: Optional[AnalysisOptions] = None
) -> Dict[str, Any]:
    """对采集结果执行全部诊断规则。

    返回 {"status": "OK" | "NO_DATA", "findings": [...], "evidence_limits": [...]}。
    会原地补全 metrics.equipment 中各单元的 z 分数、p 值与显著标记。
    """
    if options is None:
        options = AnalysisOptions.from_settings()

    kpi = metrics.get("kpi") or {}
    inspected = int(kpi.get("inspected_count") or 0)
    if inspected == 0:
        return {
            "status": "NO_DATA",
            "findings": _sort_and_number([_finding(
                "NO_DATA", "info",
                "所选范围内没有最终检测数据，无法进行质量诊断",
                {"inspected_count": 0},
                ["kpi.inspected_count"]
            )]),
            "evidence_limits": [_limit(
                "NO_DATA",
                "所选范围内没有最终检测数据（该批次可能尚未录入检测）"
            )]
        }

    annotate_equipment(metrics, options)
    limits = _limits_from_metrics(metrics)

    findings: List[Dict[str, Any]] = []
    if inspected < options.min_sample:
        limits.append(_limit(
            "INSUFFICIENT_SAMPLE",
            "最终检测数 %d 低于最小样本 %d，比率类指标波动较大，结论仅供参考"
            % (inspected, options.min_sample)
        ))
        findings.append(_finding(
            "INSUFFICIENT_SAMPLE", "info",
            "最终检测数 %d 低于最小样本 %d，比率类指标波动较大"
            % (inspected, options.min_sample),
            {"inspected_count": inspected, "min_sample": options.min_sample},
            ["kpi.inspected_count"]
        ))

    findings.extend(_defect_level(kpi, options))
    findings.extend(_defect_type(metrics, options))
    findings.extend(_capability(metrics, options))
    findings.extend(_trend(metrics, options))
    findings.extend(_equipment(metrics, options))
    findings.extend(_persistence(metrics, options))
    findings.extend(_channel_status(metrics))
    findings.extend(_retest(metrics, options))
    findings.extend(_temperature(metrics, options))
    findings.extend(_data_quality(metrics))

    return {
        "status": "OK",
        "findings": _sort_and_number(findings),
        "evidence_limits": limits
    }
