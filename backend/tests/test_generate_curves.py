"""曲线生成 / 导入 / 校验的 MongoDB 集成测试（第三阶段）。

全部在 battery_mes_unittest 中执行；模板由生成器写入测试库，
身份数据仅来自测试夹具，不使用 A 的业务数据。
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[2]
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from tests import base  # noqa: E402

from app.db.indexes import CURVE_COLLECTION, OUTBOX_COLLECTION  # noqa: E402
from app.db.mongodb import mongodb  # noqa: E402
from app.services.curve_service import CurveService  # noqa: E402
from scripts import curve_data, generate_curves, generate_templates, import_curves  # noqa: E402
from scripts import validate_curves  # noqa: E402
from tests.fixtures import formation_template, sample_identities  # noqa: E402


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


class CurveGenerationIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        generate_templates.generate(apply=True)

    def setUp(self):
        db = mongodb.get_database()
        base.assert_safe_database(db.name)
        db[CURVE_COLLECTION].delete_many({})
        db[OUTBOX_COLLECTION].delete_many({})

    # ------------------------------------------------------------------
    # 计划 / 写入 / 幂等
    # ------------------------------------------------------------------
    def test_dry_run_plan_does_not_write(self):
        plan = generate_curves.build_plan(sample_identities())

        self.assertEqual(plan["summary"]["docs_to_create"], 36)
        self.assertGreater(plan["summary"]["estimated_points"], 0)
        self.assertEqual(
            CurveService.get_collection().count_documents({}), 0
        )

        previews = generate_curves.preview_documents(plan, limit=2)
        self.assertEqual(len(previews), 2)
        self.assertGreater(previews[0]["point_count"], 0)
        self.assertEqual(
            CurveService.get_collection().count_documents({}), 0
        )

    def test_apply_is_idempotent(self):
        plan = generate_curves.build_plan(sample_identities())
        result = generate_curves.apply_plan(plan)

        self.assertEqual(result["created"], 36)
        self.assertEqual(result["invalid"], 0)
        self.assertEqual(
            CurveService.get_collection().count_documents({}), 36
        )

        second_plan = generate_curves.build_plan(sample_identities())
        self.assertEqual(second_plan["summary"]["docs_to_create"], 0)
        self.assertEqual(
            second_plan["summary"]["existing_docs_skipped"], 36
        )

        second = generate_curves.apply_plan(second_plan)
        self.assertEqual(second["created"], 0)
        self.assertEqual(
            CurveService.get_collection().count_documents({}), 36
        )

        document = CurveService.get_curve(
            "FC-UNIT-000001", "FORMATION", 1,
            bind_id=9001, include_points=True
        )
        self.assertIsNotNone(document)
        self.assertEqual(document["bind_id"], 9001)
        self.assertGreater(document["point_count"], 0)

    def test_missing_template_blocks_generation(self):
        identities = [dict(sample_identities()[0])]
        identities[0]["model_id"] = "MODEL-NOT-EXIST"

        with self.assertRaises(curve_data.CurveDataError) as ctx:
            generate_curves.build_plan(identities)
        self.assertIn("缺少启用工艺模板", str(ctx.exception))

    def test_volume_guard(self):
        with self.assertRaises(curve_data.CurveDataError):
            generate_curves.build_plan(sample_identities(), max_docs=1)

        plan = generate_curves.build_plan(
            sample_identities(), max_docs=1, allow_large=True
        )
        self.assertEqual(plan["summary"]["docs_to_create"], 36)

    # ------------------------------------------------------------------
    # 导入 / 校验
    # ------------------------------------------------------------------
    def test_import_file_and_validate(self):
        document = curve_data.build_curve_documents(
            sample_identities()[0], formation_template(3)
        )[0]

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "curves.jsonl")
            with io.open(path, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(document, ensure_ascii=False) + "\n")

            loaded = curve_data.load_curve_file(path)
            self.assertEqual(len(loaded["documents"]), 1)
            self.assertEqual(loaded["errors"], [])

            result = import_curves.import_documents(loaded["documents"])
            self.assertEqual(result["created"], 1)
            self.assertEqual(
                CurveService.get_collection().count_documents({}), 1
            )

            again = import_curves.import_documents(loaded["documents"])
            self.assertEqual(again["created"], 0)
            self.assertEqual(again["skipped"], 1)
            self.assertEqual(
                CurveService.get_collection().count_documents({}), 1
            )

        validation = validate_curves.validate_collection(
            batch_no="BATCH-UNIT-001"
        )
        self.assertEqual(validation["checked"], 1)
        self.assertEqual(validation["invalid"], 0)
        self.assertEqual(validation["duplicates"], 0)

    def test_cli_dry_run_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "identities.json")
            with io.open(path, "w", encoding="utf-8") as handle:
                json.dump(sample_identities()[:2], handle, ensure_ascii=False)

            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = generate_curves.main([
                    "--identities", path, "--json", "--preview", "1"
                ])

        self.assertEqual(code, 0)
        output = json.loads(buffer.getvalue())
        self.assertFalse(output["applied"])
        self.assertEqual(output["summary"]["docs_to_create"], 18)
        self.assertEqual(
            CurveService.get_collection().count_documents({}), 0
        )


if __name__ == "__main__":
    unittest.main()
