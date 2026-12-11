"""建议动作库：发现类别 → 典型原因与面向一线角色的标准建议。

同一张表有两个用途：
1. 放进提示词的 suggestion_library，约束 LLM 的建议范围；
2. 规则版简报（LLM 不可用时）直接取用，保证两种来源的建议口径一致。

内容面向磷酸铁锂电芯的化成-分容-分选工序，属于课程演示用的通用工艺经验，
不是真实产线的作业标准。
"""

from typing import Any, Dict, List, Optional

# 严重度 → 建议优先级
SEVERITY_PRIORITY = {"high": "P1", "medium": "P2", "low": "P3"}

SUGGEST_LIBRARY: Dict[str, Dict[str, Any]] = {
    "CAPACITY_LOW": {
        "title": "容量偏低",
        "causes": [
            "化成不充分或工步提前截止，活性物质未完全活化",
            "静置时长不足，或分容截止电压与工艺模板不一致",
            "环境温度偏低，分容测得的放电容量偏低"
        ],
        "actions": [
            {"priority": "P2", "target_role": "巡检员",
             "action": "抽查容量偏低电芯所在通道的化成与分容曲线，确认是否有工步提前截止"},
            {"priority": "P2", "target_role": "工艺工程师",
             "action": "核对静置时长、分容截止电压是否与启用的工艺模板一致"}
        ]
    },
    "CAPACITY_HIGH": {
        "title": "容量偏高",
        "causes": [
            "注液量偏多或化成过度，超出分选上限",
            "分容柜该通道的电流采样偏置，测得容量偏高"
        ],
        "actions": [
            {"priority": "P2", "target_role": "设备工程师",
             "action": "复核容量偏高电芯所在通道的电流采样校准"},
            {"priority": "P2", "target_role": "工艺工程师",
             "action": "核对注液量与化成工步参数是否偏离工艺模板"}
        ]
    },
    "ACIR_HIGH": {
        "title": "内阻超标",
        "causes": [
            "探针接触压力不足或表面污染，接触电阻偏大",
            "极耳焊接质量波动，电芯内阻升高",
            "注液量不足或化成不充分，SEI 膜阻抗偏大"
        ],
        "actions": [
            {"priority": "P2", "target_role": "设备工程师",
             "action": "检查内阻超标电芯所在通道的探针接触压力与洁净度"},
            {"priority": "P2", "target_role": "工艺工程师",
             "action": "核对注液量与化成工艺，排查极耳焊接质量"}
        ]
    },
    "K_HIGH": {
        "title": "K 值超标",
        "causes": [
            "存储温度偏高或静置时长控制不一致，自放电偏大",
            "电芯内部微短路或杂质，引起压降过快"
        ],
        "actions": [
            {"priority": "P2", "target_role": "工艺工程师",
             "action": "核查存储温度与静置时长，对 K 值偏大的电芯加做自放电复查"},
            {"priority": "P2", "target_role": "质检员",
             "action": "对 K 值超标电芯复测开路电压，确认压降是否可复现"}
        ]
    },
    "COMPLEX_MISMATCH": {
        "title": "复合错位",
        "causes": [
            "各项单项指标均在合格范围，但组合后未命中任何一条分选规则"
        ],
        "actions": [
            {"priority": "P2", "target_role": "系统管理员",
             "action": "核对该型号各档分选规则的区间是否嵌套、有无空隙"}
        ]
    },
    "RULE_MISSING": {
        "title": "缺少合格规则",
        "causes": [
            "该型号没有处于生效期的 A/B 档分选规则"
        ],
        "actions": [
            {"priority": "P1", "target_role": "系统管理员",
             "action": "为该型号补齐或启用 A/B 档分选规则，并对相关批次重新执行分选"}
        ]
    },
    "CAPABILITY": {
        "title": "工艺能力不足",
        "causes": [
            "容量分布相对合格区间过宽，即使均值居中也会有固定比例的电芯落在区间外"
        ],
        "actions": [
            {"priority": "P2", "target_role": "工艺工程师",
             "action": "评估来料一致性与化成工艺稳定性，缩小容量分布的标准差"}
        ]
    },
    "DEFECT_LEVEL": {
        "title": "不良率水平",
        "causes": [
            "不良率由分选规则阈值与容量分布共同决定"
        ],
        "actions": [
            {"priority": "P2", "target_role": "质检员",
             "action": "加密抽检频次，跟踪不良率是否持续偏离目标区间"}
        ]
    },
    "TREND": {
        "title": "不良率趋势",
        "causes": [
            "来料批次或设备状态随时间漂移"
        ],
        "actions": [
            {"priority": "P2", "target_role": "质检员",
             "action": "加密抽检频次，对比当日来料批次与设备排产"}
        ]
    },
    "CABINET": {
        "title": "机柜质量异常",
        "causes": [
            "机柜散热或温控异常，影响整柜电芯的测试结果",
            "机柜内多个通道的夹具或采样线老化"
        ],
        "actions": [
            {"priority": "P1", "target_role": "设备工程师",
             "action": "检查该机柜的温度探头、散热与风道，复核该机柜通道的电压采样校准"},
            {"priority": "P2", "target_role": "巡检员",
             "action": "对该机柜后续批次加密关注，确认异常是否持续出现"}
        ]
    },
    "BATCH_PERSISTENCE": {
        "title": "跨批次持续异常",
        "causes": [
            "同一机柜在相邻批次重复出现异常，倾向于设备侧的持续性故障"
        ],
        "actions": [
            {"priority": "P1", "target_role": "设备工程师",
             "action": "对该机柜停机检修，排查温控、夹具与采样通道"},
            {"priority": "P2", "target_role": "质检员",
             "action": "评估该机柜已测电芯是否需要复测"}
        ]
    },
    "CHANNEL": {
        "title": "通道不良率异常",
        "causes": [
            "通道夹具接触不良或电压采样线松动",
            "单个通道样本量有限，偶发波动也可能造成偏高"
        ],
        "actions": [
            {"priority": "P2", "target_role": "设备工程师",
             "action": "检查该通道的夹具接触内阻与电压采样线，必要时停用该通道"},
            {"priority": "P2", "target_role": "质检员",
             "action": "对该通道已测的降级与报废电芯安排复测"}
        ]
    },
    "CHANNEL_STATUS": {
        "title": "通道停用或机柜状态异常",
        "causes": [
            "通道被置为停用或校准中，机柜处于维护或故障状态"
        ],
        "actions": [
            {"priority": "P2", "target_role": "设备工程师",
             "action": "对停用通道挂牌检修；校准中的通道完工后恢复为可用"}
        ]
    },
    "RETEST": {
        "title": "复测降档",
        "causes": [
            "首次检测可能存在接触或操作偏差，复测结果更接近真实水平"
        ],
        "actions": [
            {"priority": "P2", "target_role": "质检员",
             "action": "对复测后降档的电芯按规程再次复测确认，不得直接放行"}
        ]
    },
    "TEMPERATURE_CORRELATION": {
        "title": "温度相关性",
        "causes": [
            "环境温度偏低时放电容量通常偏低；温度偏高会加快自放电（K 值偏大）",
            "曲线为抽样证据时，相关性只能作为线索，不能当作因果结论"
        ],
        "actions": [
            {"priority": "P2", "target_role": "设备工程师",
             "action": "核对车间环境温度记录与机柜温控状态"},
            {"priority": "P2", "target_role": "工艺工程师",
             "action": "确认静置与分容工步的环境温度是否在工艺要求范围内"}
        ]
    },
    "DATA_QUALITY": {
        "title": "数据质量",
        "causes": [
            "分选未完成或规则配置缺失，导致最终检测记录处于中间状态"
        ],
        "actions": [
            {"priority": "P1", "target_role": "系统管理员",
             "action": "检查残留的 PENDING 最终检测与规则配置，按既有流程对相关批次重新执行分选"}
        ]
    }
}


def key_for_finding(finding: Dict[str, Any]) -> Optional[str]:
    """把一条发现映射到建议库的键；无需建议的类别返回 None。"""
    category = finding.get("category")
    if category == "DEFECT_TYPE":
        primary = (finding.get("evidence") or {}).get("primary_type")
        # 主因类型不在建议库里时不给建议，避免套用不相干的原因与动作
        return str(primary) if primary in SUGGEST_LIBRARY else None
    if category == "DEFECT_LEVEL":
        return "DEFECT_LEVEL"
    if category in ("CABINET", "CHANNEL", "BATCH_PERSISTENCE", "CHANNEL_STATUS",
                    "TREND", "RETEST", "TEMPERATURE_CORRELATION", "DATA_QUALITY",
                    "CAPABILITY"):
        return category
    return None


def keys_for_findings(findings: List[Dict[str, Any]]) -> List[str]:
    """按发现顺序收集相关建议键（去重，保持先后）。"""
    keys: List[str] = []
    for finding in findings:
        key = key_for_finding(finding)
        if key and key not in keys:
            keys.append(key)
    return keys


def entries_for_keys(keys: List[str]) -> List[Dict[str, Any]]:
    """生成放入提示词 suggestion_library 的条目。"""
    return [
        {
            "category": key,
            "title": SUGGEST_LIBRARY[key]["title"],
            "causes": list(SUGGEST_LIBRARY[key]["causes"]),
            "actions": [dict(item) for item in SUGGEST_LIBRARY[key]["actions"]]
        }
        for key in keys
        if key in SUGGEST_LIBRARY
    ]


def actions_for_findings(
    findings: List[Dict[str, Any]], limit: int = 6
) -> List[Dict[str, Any]]:
    """规则版简报的操作建议：按发现严重度定优先级，逐条关联发现编号。"""
    actions: List[Dict[str, Any]] = []
    seen = set()
    for finding in findings:
        if finding.get("severity") not in SEVERITY_PRIORITY:
            continue
        key = key_for_finding(finding)
        if key is None or key not in SUGGEST_LIBRARY:
            continue
        priority = SEVERITY_PRIORITY[finding["severity"]]
        for item in SUGGEST_LIBRARY[key]["actions"]:
            marker = (item["target_role"], item["action"])
            if marker in seen:
                continue
            seen.add(marker)
            actions.append({
                "priority": priority,
                "target_role": item["target_role"],
                "action": item["action"],
                "related_ref": finding.get("id")
            })
            if len(actions) >= limit:
                return actions
    return actions
