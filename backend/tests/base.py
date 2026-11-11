"""测试基础设施。

所有测试写入独立数据库 battery_mes_unittest，并在结束时删除，
避免污染业务库 battery_mes。
"""

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.db.indexes import CURVE_COLLECTION, OUTBOX_COLLECTION, TEMPLATE_COLLECTION  # noqa: E402
from app.db.indexes import ensure_indexes  # noqa: E402
from app.db.mongodb import mongodb  # noqa: E402

TEST_DB = "battery_mes_unittest"

COLLECTIONS = (CURVE_COLLECTION, TEMPLATE_COLLECTION, OUTBOX_COLLECTION)


def setup_test_db():
    if TEST_DB == settings.MONGODB_DATABASE:
        raise RuntimeError(
            "MONGODB_DATABASE 与测试库同名，拒绝运行测试以免清空业务数据"
        )

    mongodb.use_database(TEST_DB)
    mongodb.connect()
    mongodb.client.drop_database(TEST_DB)
    db = mongodb.get_database()
    ensure_indexes(db)
    return db


def teardown_test_db():
    # 应用退出时可能已关闭单例 client，这里用独立短连接清理测试库
    from pymongo import MongoClient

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


def clear_collections():
    db = mongodb.get_database()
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
