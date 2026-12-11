"""测试基础设施。

隔离原则：
- 每次运行使用唯一 MongoDB 测试库 `battery_mes_unittest_<uuid>`，
  并发测试不会互相清库；
- 只允许删除该前缀的测试库，禁止 drop `battery_mes` 等业务库；
- B 测试默认把 Vastbase 视为“未配置”，避免误写共享真库；
  A 的真库测试需显式 `RUN_VASTBASE_TESTS=1`（见 test_vastbase_api.py）。
"""

import sys
import uuid
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.db.indexes import AI_BRIEF_COLLECTION, CURVE_COLLECTION, OUTBOX_COLLECTION, TEMPLATE_COLLECTION  # noqa: E402
from app.db.indexes import ensure_indexes  # noqa: E402
from app.db.mongodb import mongodb  # noqa: E402

TEST_DB_PREFIX = "battery_mes_unittest_"
TEST_DB = TEST_DB_PREFIX + uuid.uuid4().hex[:12]

FORBIDDEN_DATABASES = {
    "battery_mes",
    "admin",
    "local",
    "config"
}

COLLECTIONS = (
    CURVE_COLLECTION, TEMPLATE_COLLECTION, OUTBOX_COLLECTION, AI_BRIEF_COLLECTION
)

_VASTBASE_ORIGINAL_IS_CONFIGURED = None


def assert_safe_database(name):
    """测试库安全白名单：只允许唯一测试库前缀，禁止业务库。"""

    if not name or name in FORBIDDEN_DATABASES:
        raise RuntimeError("拒绝操作非测试数据库：%r" % (name,))
    if name == settings.MONGODB_DATABASE:
        raise RuntimeError(
            "MONGODB_DATABASE 与测试库同名，拒绝运行测试以免清空业务数据"
        )
    if not name.startswith(TEST_DB_PREFIX):
        raise RuntimeError(
            "测试库名必须以 %s 开头，实际为 %r"
            % (TEST_DB_PREFIX, name)
        )


def _isolate_vastbase():
    """B 测试默认视为 Vastbase 未配置，避免访问共享真库。"""

    global _VASTBASE_ORIGINAL_IS_CONFIGURED

    from app.db.vastbase import vastbase

    if _VASTBASE_ORIGINAL_IS_CONFIGURED is None:
        _VASTBASE_ORIGINAL_IS_CONFIGURED = vastbase.is_configured
        vastbase.is_configured = lambda: False


def _restore_vastbase():
    global _VASTBASE_ORIGINAL_IS_CONFIGURED

    if _VASTBASE_ORIGINAL_IS_CONFIGURED is not None:
        from app.db.vastbase import vastbase

        vastbase.is_configured = _VASTBASE_ORIGINAL_IS_CONFIGURED
        _VASTBASE_ORIGINAL_IS_CONFIGURED = None


def setup_test_db():
    assert_safe_database(TEST_DB)
    _isolate_vastbase()

    mongodb.use_database(TEST_DB)
    mongodb.connect()
    mongodb.client.drop_database(TEST_DB)
    db = mongodb.get_database()
    ensure_indexes(db)
    return db


def teardown_test_db():
    # 应用退出时可能已关闭单例 client，这里用独立短连接清理测试库
    from pymongo import MongoClient

    assert_safe_database(TEST_DB)

    client = MongoClient(
        settings.MONGODB_URI,
        serverSelectionTimeoutMS=settings.MONGODB_SERVER_SELECTION_TIMEOUT_MS
    )
    try:
        client.drop_database(TEST_DB)
    finally:
        client.close()

    mongodb.use_database(None)
    mongodb.reset()
    _restore_vastbase()


def clear_collections():
    db = mongodb.get_database()
    assert_safe_database(db.name)
    for name in COLLECTIONS:
        db[name].delete_many({})


def curve_payload(**overrides):
    """构造一条合法曲线；测试按需覆盖字段。"""

    payload = {
        "cell_code": "FC-TEST-000001",
        "batch_no": "BATCH-TEST-001",
        "bind_id": 1001,
        "process_type": "FORMATION",
        "step_no": 1,
        "step_name": "恒流充电",
        "sampling_interval_ms": 1000,
        "points": [
            {
                "elapsed_s": 0,
                "voltage_v": 3.0,
                "current_a": 10.0,
                "temperature_c": 25.0
            },
            {
                "elapsed_s": 1800,
                "voltage_v": 3.2,
                "current_a": 10.0,
                "temperature_c": 26.0
            },
            {
                "elapsed_s": 3600,
                "voltage_v": 3.4,
                "current_a": 10.0,
                "temperature_c": 27.0
            }
        ]
    }
    payload.update(overrides)
    return payload


def template_payload(**overrides):
    payload = {
        "template_code": "TPL-LFP-001",
        "template_name": "LFP 化成模板",
        "model_id": "MODEL-LFP-280A",
        "process_type": "FORMATION",
        "sampling_interval_ms": 1000,
        "steps": [
            {
                "step_no": 1,
                "step_name": "恒流充电",
                "mode": "CC_CHARGE",
                "current_a": 28.0,
                "voltage_min_v": 2.5,
                "voltage_max_v": 3.65,
                "duration_s": 3600,
                "temperature_min_c": 10,
                "temperature_max_c": 45,
                "sampling_interval_ms": 1000
            },
            {
                "step_no": 2,
                "step_name": "静置",
                "mode": "REST",
                "current_a": 0,
                "voltage_min_v": 2.5,
                "voltage_max_v": 3.65,
                "duration_s": 600,
                "temperature_min_c": 10,
                "temperature_max_c": 45,
                "sampling_interval_ms": 1000
            }
        ]
    }
    payload.update(overrides)
    return payload
