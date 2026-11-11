"""工艺模板生成器测试（第三阶段）。

全部写入 battery_mes_unittest，不触碰正式库 battery_mes。
"""

import copy
import sys
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[2]
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from tests import base  # noqa: E402

from app.db.mongodb import mongodb  # noqa: E402
from app.schemas.template import TemplateCreate  # noqa: E402
from app.services.template_service import TemplateService  # noqa: E402
from scripts import generate_templates as generator  # noqa: E402

FORMATION_CODE = "TPL-LFP-280A-FORMATION"
GRADING_CODE = "TPL-LFP-280A-GRADING"


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


def payload_for(process_type, version, seed=None):
    seed = generator.DEFAULT_SEED if seed is None else seed
    for payload in generator.build_templates(seed):
        if payload["process_type"] == process_type \
                and payload["version"] == version:
            return copy.deepcopy(payload)
    raise AssertionError("找不到 payload：%s v%s" % (process_type, version))


class TemplateGenerationTest(unittest.TestCase):
    def setUp(self):
        base.clear_collections()

    # ------------------------------------------------------------------
    # 模板内容
    # ------------------------------------------------------------------
    def test_formation_template_generation(self):
        payload = payload_for("FORMATION", 3)

        self.assertEqual(payload["template_code"], FORMATION_CODE)
        self.assertEqual(payload["model_id"], generator.MODEL_ID)
        self.assertEqual(payload["process_type"], "FORMATION")
        self.assertTrue(payload["is_active"])
        self.assertEqual(
            len(payload["steps"]), len(generator.BASE_FORMATION_STEPS)
        )

        modes = [step["mode"] for step in payload["steps"]]
        self.assertEqual(modes[0], "REST")
        self.assertIn("CC_CHARGE", modes)
        self.assertIn("CC_DISCHARGE", modes)
        self.assertIn("CV_CHARGE", modes)
        self.assertEqual(payload["steps"][0]["step_name"], "静置预热")

    def test_grading_template_generation(self):
        payload = payload_for("GRADING", 3)

        self.assertEqual(payload["template_code"], GRADING_CODE)
        self.assertEqual(payload["process_type"], "GRADING")
        self.assertEqual(
            len(payload["steps"]), len(generator.BASE_GRADING_STEPS)
        )

        discharge_steps = [
            step for step in payload["steps"]
            if step["mode"] == "CC_DISCHARGE"
        ]
        self.assertTrue(discharge_steps)
        self.assertTrue(all(step["current_a"] < 0 for step in discharge_steps))
        self.assertTrue(
            any("容量测试" in step["step_name"] for step in payload["steps"])
        )

    def test_all_payloads_pass_schema_validation(self):
        payloads = generator.build_templates()

        self.assertEqual(len(payloads), 6)
        for payload in payloads:
            TemplateCreate.model_validate(payload)

    def test_step_order_is_sequential(self):
        for payload in generator.build_templates():
            numbers = [step["step_no"] for step in payload["steps"]]
            self.assertEqual(
                numbers, list(range(1, len(numbers) + 1)),
                msg="%s v%s" % (
                    payload["template_code"], payload["version"]
                )
            )

    def test_parameter_bounds_are_reasonable(self):
        for payload in generator.build_templates():
            self.assertGreaterEqual(payload["sampling_interval_ms"], 10)
            self.assertLessEqual(payload["sampling_interval_ms"], 600000)

            for step in payload["steps"]:
                self.assertGreaterEqual(step["voltage_min_v"], 2.5)
                self.assertLessEqual(
                    step["voltage_min_v"], step["voltage_max_v"]
                )
                self.assertLessEqual(step["voltage_max_v"], 3.65)

                self.assertGreater(step["duration_s"], 0)
                self.assertLessEqual(step["duration_s"], 10_000_000)

                self.assertLess(
                    step["temperature_min_c"], step["temperature_max_c"]
                )
                self.assertGreaterEqual(step["temperature_min_c"], -60)
                self.assertLessEqual(step["temperature_max_c"], 200)

                self.assertLessEqual(abs(step["current_a"]), 280.0)
                self.assertLessEqual(step["sampling_interval_ms"], 600000)

                if step["mode"] == "REST":
                    self.assertEqual(step["current_a"], 0.0)
                elif step["mode"] == "CC_CHARGE":
                    self.assertGreater(step["current_a"], 0)
                elif step["mode"] == "CC_DISCHARGE":
                    self.assertLess(step["current_a"], 0)
                elif step["mode"] == "CV_CHARGE":
                    self.assertGreater(step["current_a"], 0)

    def test_seed_is_reproducible(self):
        self.assertEqual(
            generator.build_templates(seed=7),
            generator.build_templates(seed=7)
        )
        self.assertNotEqual(
            generator.build_templates(seed=7),
            generator.build_templates(seed=8)
        )

    # ------------------------------------------------------------------
    # dry-run / 写入
    # ------------------------------------------------------------------
    def test_dry_run_does_not_write(self):
        collection = TemplateService.get_collection()

        outcome = generator.generate(apply=False)

        self.assertFalse(outcome["applied"])
        self.assertIsNone(outcome["result"])
        self.assertEqual(outcome["plan"]["summary"]["create"], 6)
        self.assertEqual(collection.count_documents({}), 0)

    def test_apply_writes_only_to_test_database(self):
        self.assertEqual(mongodb.get_database().name, base.TEST_DB)

        outcome = generator.generate(apply=True)
        result = outcome["result"]

        self.assertTrue(outcome["applied"])
        self.assertEqual(result["summary"]["created"], 6)
        self.assertEqual(result["summary"]["error"], 0)
        self.assertEqual(
            TemplateService.get_collection().count_documents({}), 6
        )

        for process_type, code in (
            ("FORMATION", FORMATION_CODE),
            ("GRADING", GRADING_CODE)
        ):
            versions = TemplateService.list_versions(
                template_code=code,
                process_type=process_type
            )
            self.assertEqual(versions["total"], 3)

            active = TemplateService.get_active(
                template_code=code, process_type=process_type
            )
            self.assertEqual(active["version"], 3)
            self.assertIsNotNone(active["effective_from"])

            first = TemplateService.get_version(code, 1)
            self.assertFalse(first["is_active"])
            self.assertIn("created_at", first)

    def test_repeat_apply_is_idempotent(self):
        generator.generate(apply=True)
        collection = TemplateService.get_collection()

        snapshot = {
            (doc["template_code"], doc["version"]): str(doc["_id"])
            for doc in collection.find({})
        }

        second_plan = generator.plan_templates()
        self.assertEqual(second_plan["summary"]["create"], 0)
        self.assertEqual(second_plan["summary"]["skip"], 6)

        second = generator.generate(apply=True)
        self.assertEqual(second["result"]["summary"]["created"], 0)
        self.assertEqual(second["result"]["summary"]["skipped"], 6)
        self.assertEqual(collection.count_documents({}), 6)

        current = {
            (doc["template_code"], doc["version"]): str(doc["_id"])
            for doc in collection.find({})
        }
        self.assertEqual(snapshot, current)

    def test_history_version_is_not_overwritten(self):
        generator.generate(apply=True)
        before = TemplateService.get_version(FORMATION_CODE, 1)

        generator.generate(apply=True)
        after = TemplateService.get_version(FORMATION_CODE, 1)

        self.assertEqual(before["id"], after["id"])
        self.assertEqual(before["steps"], after["steps"])
        self.assertEqual(before["created_at"], after["created_at"])
        self.assertIsNone(after["effective_to"])

    def test_conflict_blocks_whole_group(self):
        modified = payload_for("FORMATION", 1)
        modified["steps"][0]["duration_s"] += 60
        TemplateService.create_template(modified)

        plan = generator.plan_templates()

        formation_actions = {
            item["version"]: item["action"]
            for item in plan["actions"]
            if item["process_type"] == "FORMATION"
        }
        self.assertEqual(formation_actions[1], "conflict")
        self.assertEqual(formation_actions[2], "blocked")
        self.assertEqual(formation_actions[3], "blocked")

        grading_actions = [
            item for item in plan["actions"]
            if item["process_type"] == "GRADING"
        ]
        self.assertTrue(
            all(item["action"] == "create" for item in grading_actions)
        )

        result = generator.apply_plan(plan)
        self.assertEqual(result["summary"]["created"], 3)
        self.assertEqual(result["summary"]["conflict"], 1)
        self.assertEqual(result["summary"]["blocked"], 2)
        self.assertEqual(
            TemplateService.get_collection().count_documents({}), 4
        )

        stored = TemplateService.get_version(FORMATION_CODE, 1)
        self.assertEqual(stored["steps"][0]["duration_s"],
                         modified["steps"][0]["duration_s"])

    def test_unrelated_template_is_untouched(self):
        TemplateService.create_template(base.template_payload())

        generator.generate(apply=True)

        self.assertEqual(
            TemplateService.get_collection().count_documents({}), 7
        )
        untouched = TemplateService.get_version("TPL-LFP-001", 1)
        self.assertEqual(untouched["steps"][0]["current_a"], 28.0)


if __name__ == "__main__":
    unittest.main()
