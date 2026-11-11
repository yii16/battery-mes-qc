"""测试夹具：模板与身份数据（不访问数据库）。"""

import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[2]
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from scripts import generate_templates  # noqa: E402

MODEL_ID = "MODEL-LFP-280A"


def template_for(process_type, version=3):
    spec = [
        item for item in generate_templates.TEMPLATE_SPECS
        if item["process_type"] == process_type
    ][0]
    return generate_templates.build_template(
        spec, version, generate_templates.DEFAULT_SEED
    )


def formation_template(version=3):
    return template_for("FORMATION", version)


def grading_template(version=3):
    return template_for("GRADING", version)


def sample_identities():
    return [
        {
            "cell_code": "FC-UNIT-000001",
            "batch_no": "BATCH-UNIT-001",
            "bind_id": 9001,
            "process_type": "FORMATION",
            "model_id": MODEL_ID,
            "equipment_code": "CAB-01",
            "operator": None
        },
        {
            "cell_code": "FC-UNIT-000001",
            "batch_no": "BATCH-UNIT-001",
            "bind_id": 9002,
            "process_type": "GRADING",
            "model_id": MODEL_ID,
            "equipment_code": "CAB-02",
            "operator": None
        },
        {
            "cell_code": "FC-UNIT-000002",
            "batch_no": "BATCH-UNIT-001",
            "bind_id": 9003,
            "process_type": "FORMATION",
            "model_id": MODEL_ID,
            "equipment_code": "CAB-01",
            "operator": None
        },
        {
            "cell_code": "FC-UNIT-000002",
            "batch_no": "BATCH-UNIT-001",
            "bind_id": 9004,
            "process_type": "GRADING",
            "model_id": MODEL_ID,
            "equipment_code": "CAB-02",
            "operator": None
        }
    ]
