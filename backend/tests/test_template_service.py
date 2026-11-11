import unittest

from tests import base

from app.core.errors import AppError
from app.services.template_service import TemplateService


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


class TemplateServiceTest(unittest.TestCase):
    def setUp(self):
        base.clear_collections()

    def test_create_auto_version_and_duplicate(self):
        first = TemplateService.create_template(base.template_payload())
        self.assertEqual(first["version"], 1)
        self.assertFalse(first["is_active"])

        second = TemplateService.create_template(base.template_payload())
        self.assertEqual(second["version"], 2)

        with self.assertRaises(AppError) as ctx:
            TemplateService.create_template(
                base.template_payload(version=2)
            )
        self.assertEqual(ctx.exception.code, 4009)

    def test_activation_supersedes_previous(self):
        TemplateService.create_template(
            base.template_payload(version=1, is_active=True)
        )
        # v2 创建即启用 -> v1 被停用并写入 effective_to
        TemplateService.create_template(
            base.template_payload(version=2, is_active=True)
        )

        old = TemplateService.get_version("TPL-LFP-001", 1)
        self.assertFalse(old["is_active"])
        self.assertIsNotNone(old["effective_to"])

        result = TemplateService.activate_version("TPL-LFP-001", 1)
        self.assertTrue(result["is_active"])

        active = TemplateService.get_active(
            model_id="MODEL-LFP-280A", process_type="FORMATION"
        )
        self.assertEqual(active["version"], 1)
        self.assertIsNotNone(active["effective_from"])

        new = TemplateService.get_version("TPL-LFP-001", 2)
        self.assertFalse(new["is_active"])
        self.assertIsNotNone(new["effective_to"])

    def test_retire_leaves_no_active_template(self):
        TemplateService.create_template(
            base.template_payload(is_active=True)
        )
        TemplateService.retire_version("TPL-LFP-001", 1)

        self.assertIsNone(
            TemplateService.get_active(template_code="TPL-LFP-001")
        )

    def test_metadata_update_and_steps_immutable(self):
        TemplateService.create_template(base.template_payload())

        TemplateService.update_metadata(
            "TPL-LFP-001", 1, {"template_name": "重命名模板"}
        )
        document = TemplateService.get_version("TPL-LFP-001", 1)
        self.assertEqual(document["template_name"], "重命名模板")
        self.assertEqual(len(document["steps"]), 2)

        with self.assertRaises(AppError) as ctx:
            TemplateService.update_metadata("TPL-LFP-001", 1, {})
        self.assertEqual(ctx.exception.code, 4001)

    def test_latest_only_list(self):
        TemplateService.create_template(base.template_payload())
        TemplateService.create_template(base.template_payload())

        data = TemplateService.list_templates(
            template_code="TPL-LFP-001", latest_only=True
        )
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["version"], 2)

    def test_invalid_step_mode_rejected(self):
        payload = base.template_payload()
        payload["steps"][0]["current_a"] = -10

        with self.assertRaises(AppError) as ctx:
            TemplateService.create_template(payload)
        self.assertEqual(ctx.exception.code, 4001)

    def test_duplicate_step_no_rejected(self):
        payload = base.template_payload()
        payload["steps"][1]["step_no"] = 1

        with self.assertRaises(AppError):
            TemplateService.create_template(payload)

    def test_missing_version_returns_404(self):
        with self.assertRaises(AppError) as ctx:
            TemplateService.get_version("TPL-NOT-EXIST", 9)
        self.assertEqual(ctx.exception.code, 4004)


if __name__ == "__main__":
    unittest.main()
