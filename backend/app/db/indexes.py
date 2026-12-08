"""MongoDB 索引的唯一声明点。

scripts/init_mongodb.py 和测试都调用这里，避免两处索引定义漂移。

关于曲线唯一键的说明（与 A 的关系库对齐）：
- Vastbase `mes_process_curve_ref` 的唯一键是 (bind_id, process_type, step_no)；
- `mes_channel_bind_log` 允许同一电芯复测，复测会产生新的 bind_id；
- 因此 MongoDB 的业务唯一键必须是 (cell_code, process_type, step_no, bind_id)，
  只到 step_no 会把复测曲线误判为重复。旧索引 uq_cell_process_step 会被清理。
"""

from typing import Dict, Iterable, List, Optional, Tuple

from pymongo import ASCENDING, DESCENDING
from pymongo.database import Database
from pymongo.errors import OperationFailure

# key -> (fields, unique)
IndexSpec = Tuple[Tuple[Tuple[str, int], ...], bool]


CURVE_COLLECTION = "cell_step_curves"
TEMPLATE_COLLECTION = "process_templates"
OUTBOX_COLLECTION = "curve_ref_outbox"
# AI 质量简报留痕（契约 01 §4.5 既定集合名；文档结构见 02_数据字典 §8）
AI_BRIEF_COLLECTION = "ai_briefings"

INDEXES: Dict[str, Dict[str, IndexSpec]] = {
    CURVE_COLLECTION: {
        "uq_cell_process_step_bind": (
            (
                ("cell_code", ASCENDING),
                ("process_type", ASCENDING),
                ("step_no", ASCENDING),
                ("bind_id", ASCENDING)
            ),
            True
        ),
        "idx_curve_batch_process": (
            (
                ("batch_no", ASCENDING),
                ("process_type", ASCENDING)
            ),
            False
        ),
        "idx_curve_bind_id": (
            (("bind_id", ASCENDING),),
            False
        ),
    },
    TEMPLATE_COLLECTION: {
        "uq_template_version": (
            (
                ("template_code", ASCENDING),
                ("version", DESCENDING)
            ),
            True
        ),
        "idx_template_active": (
            (
                ("process_type", ASCENDING),
                ("is_active", ASCENDING)
            ),
            False
        ),
        "idx_template_model_active": (
            (
                ("model_id", ASCENDING),
                ("process_type", ASCENDING),
                ("is_active", ASCENDING)
            ),
            False
        ),
    },
    OUTBOX_COLLECTION: {
        "uq_outbox_doc": (
            (("mongo_doc_id", ASCENDING),),
            True
        ),
        "idx_outbox_status_retry": (
            (
                ("status", ASCENDING),
                ("next_retry_at", ASCENDING)
            ),
            False,
        ),
    },
    # 简报按“范围最近一份”与历史列表查询：scope_key 升序 + 生成时间降序
    AI_BRIEF_COLLECTION: {
        "uq_ai_brief_id": (
            (("brief_id", ASCENDING),),
            True
        ),
        "idx_ai_brief_scope_time": (
            (
                ("scope_key", ASCENDING),
                ("generated_at", DESCENDING)
            ),
            False,
        ),
    },
}

# 旧版本建过的、必须清理的索引：collection -> {index_name: 原因}
OBSOLETE_INDEXES: Dict[str, Dict[str, str]] = {
    CURVE_COLLECTION: {
        "uq_cell_process_step": (
            "唯一键缺少 bind_id，会阻止同一电芯复测产生的新工步曲线"
        )
    }
}


def _existing_indexes(db: Database, collection: str) -> Dict[str, dict]:
    try:
        return {
            item["name"]: item
            for item in db[collection].list_indexes()
        }
    except OperationFailure:
        # 集合尚不存在
        return {}


def _normalize_keys(key_doc) -> List[Tuple[str, int]]:
    return [(str(field), int(direction)) for field, direction in key_doc.items()]


def ensure_indexes(
    db: Optional[Database] = None,
    drop_obsolete: bool = True
) -> List[Dict[str, str]]:
    """幂等创建/修正索引，返回实际执行的动作列表。"""

    if db is None:
        from app.db.mongodb import mongodb

        db = mongodb.get_database()

    actions: List[Dict[str, str]] = []

    if drop_obsolete:
        for collection, names in OBSOLETE_INDEXES.items():
            existing = _existing_indexes(db, collection)
            for name in names:
                if name in existing:
                    db[collection].drop_index(name)
                    actions.append({
                        "collection": collection,
                        "index": name,
                        "action": "dropped_obsolete"
                    })

    for collection, specs in INDEXES.items():
        existing = _existing_indexes(db, collection)

        for name, (keys, unique) in specs.items():
            desired_keys = [(field, int(direction)) for field, direction in keys]
            current = existing.get(name)

            if current is not None:
                same_keys = _normalize_keys(current["key"]) == desired_keys
                same_unique = bool(current.get("unique", False)) == unique
                if same_keys and same_unique:
                    actions.append({
                        "collection": collection,
                        "index": name,
                        "action": "unchanged"
                    })
                    continue
                # 同名但定义不同：先删后建
                db[collection].drop_index(name)
                actions.append({
                    "collection": collection,
                    "index": name,
                    "action": "recreated"
                })

            db[collection].create_index(
                desired_keys,
                name=name,
                unique=unique
            )
            if current is None:
                actions.append({
                    "collection": collection,
                    "index": name,
                    "action": "created"
                })

    return actions


def index_names(db: Optional[Database] = None) -> Dict[str, List[str]]:
    """返回各集合当前索引名，供健康检查/验收记录使用。"""

    if db is None:
        from app.db.mongodb import mongodb

        db = mongodb.get_database()

    result: Dict[str, List[str]] = {}
    for collection in INDEXES:
        result[collection] = list(_existing_indexes(db, collection).keys())
    return result


def collection_names_used() -> Iterable[str]:
    return INDEXES.keys()
