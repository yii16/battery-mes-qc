import unittest

from tests import base

from app.core.errors import AppError
from app.services.curve_service import CurveService


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


class CurveServiceTest(unittest.TestCase):
    def setUp(self):
        base.clear_collections()

    # ------------------------------------------------------------------
    # 写入与幂等
    # ------------------------------------------------------------------
    def test_create_and_idempotent(self):
        first = CurveService.create_curve(base.curve_payload())
        self.assertTrue(first["created"])
        self.assertEqual(len(first["id"]), 24)

        second = CurveService.create_curve(base.curve_payload())
        self.assertFalse(second["created"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(first["id"], second["id"])

        self.assertEqual(
            CurveService.get_collection().count_documents({}), 1
        )

    def test_same_cell_retest_with_new_bind_is_allowed(self):
        CurveService.create_curve(base.curve_payload(bind_id=1001))
        result = CurveService.create_curve(base.curve_payload(bind_id=1002))

        self.assertTrue(result["created"])
        self.assertEqual(
            CurveService.get_collection().count_documents({}), 2
        )

    def test_bulk_upsert_is_idempotent(self):
        curves = [
            base.curve_payload(cell_code="FC-TEST-000001", step_no=1),
            base.curve_payload(cell_code="FC-TEST-000002", step_no=1)
        ]

        first = CurveService.bulk_upsert(curves)
        self.assertEqual(first["created"], 2)
        self.assertEqual(first["skipped"], 0)

        second = CurveService.bulk_upsert(curves)
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["skipped"], 2)
        self.assertEqual(
            CurveService.get_collection().count_documents({}), 2
        )

        changed = base.curve_payload(
            cell_code="FC-TEST-000001",
            step_no=1,
            points=[
                {"elapsed_s": 0, "voltage_v": 3.1,
                 "current_a": 5.0, "temperature_c": 24.0},
                {"elapsed_s": 7200, "voltage_v": 3.3,
                 "current_a": 5.0, "temperature_c": 28.0}
            ]
        )
        third = CurveService.bulk_upsert([changed], overwrite=True)
        self.assertEqual(third["updated"], 1)

        document = CurveService.get_curve(
            "FC-TEST-000001", "FORMATION", 1, bind_id=1001,
            include_points=True
        )
        self.assertEqual(document["point_count"], 2)
        self.assertEqual(document["duration_s"], 7200.0)

    # ------------------------------------------------------------------
    # 校验
    # ------------------------------------------------------------------
    def test_invalid_process_type_rejected(self):
        with self.assertRaises(AppError) as ctx:
            CurveService.create_curve(
                base.curve_payload(process_type="FORMING")
            )
        self.assertEqual(ctx.exception.code, 4001)

    def test_non_monotonic_points_rejected(self):
        payload = base.curve_payload()
        payload["points"][2]["elapsed_s"] = 10

        with self.assertRaises(AppError) as ctx:
            CurveService.create_curve(payload)
        self.assertEqual(ctx.exception.code, 4001)

    def test_wrong_unit_rejected(self):
        with self.assertRaises(AppError) as ctx:
            CurveService.create_curve(
                base.curve_payload(units={
                    "voltage": "mV", "current": "A",
                    "temperature": "C", "elapsed": "s"
                })
            )
        self.assertEqual(ctx.exception.code, 4001)

    def test_missing_bind_id_rejected(self):
        payload = base.curve_payload()
        payload.pop("bind_id")

        with self.assertRaises(AppError):
            CurveService.create_curve(payload)

    # ------------------------------------------------------------------
    # 查询 / 分页
    # ------------------------------------------------------------------
    def test_list_excludes_points_and_paginates(self):
        for index in range(3):
            CurveService.create_curve(
                base.curve_payload(
                    cell_code="FC-TEST-%06d" % index,
                    batch_no="BATCH-TEST-001"
                )
            )

        page = CurveService.list_curves(
            batch_no="BATCH-TEST-001", page=1, page_size=2
        )

        self.assertEqual(page["total"], 3)
        self.assertEqual(page["pages"], 2)
        self.assertEqual(len(page["items"]), 2)
        self.assertNotIn("points", page["items"][0])
        self.assertIn("point_count", page["items"][0])

    def test_list_cell_curves_with_analysis(self):
        CurveService.create_curve(base.curve_payload())

        data = CurveService.list_cell_curves(
            "FC-TEST-000001", include_analysis=True
        )

        self.assertEqual(data["total"], 1)
        analysis = data["curves"][0]["analysis"]
        self.assertEqual(analysis["point_count"], 3)
        self.assertEqual(analysis["duration_s"], 3600.0)
        self.assertEqual(analysis["voltage"]["max_v"], 3.4)
        self.assertEqual(analysis["temperature"]["max_c"], 27.0)
        self.assertEqual(analysis["temperature"]["max_at_s"], 3600.0)

    # ------------------------------------------------------------------
    # 聚合分析
    # ------------------------------------------------------------------
    def test_analysis_trapezoid_integral(self):
        curve = CurveService.create_curve(base.curve_payload())
        result = CurveService.analyze(curve["id"])
        analysis = result["analysis"]

        # 恒流 10A 充电 3600s -> 10Ah
        self.assertAlmostEqual(analysis["integral"]["net_ah"], 10.0, places=4)
        self.assertAlmostEqual(analysis["integral"]["charge_ah"], 10.0, places=4)
        self.assertAlmostEqual(analysis["integral"]["discharge_ah"], 0.0, places=4)
        self.assertAlmostEqual(analysis["voltage"]["min_v"], 3.0, places=4)
        self.assertAlmostEqual(analysis["voltage"]["avg_v"], 3.2, places=4)
        self.assertEqual(analysis["sampling_interval_avg_ms"], 1800000.0)

    def test_analysis_discharge_sign(self):
        payload = base.curve_payload(points=[
            {"elapsed_s": 0, "voltage_v": 3.4,
             "current_a": -10.0, "temperature_c": 26.0},
            {"elapsed_s": 1800, "voltage_v": 3.2,
             "current_a": -10.0, "temperature_c": 28.0},
            {"elapsed_s": 3600, "voltage_v": 3.0,
             "current_a": -10.0, "temperature_c": 30.0}
        ])
        curve = CurveService.create_curve(payload)
        analysis = CurveService.analyze(curve["id"])["analysis"]

        self.assertAlmostEqual(analysis["integral"]["discharge_ah"], 10.0, places=4)
        self.assertAlmostEqual(analysis["integral"]["net_ah"], -10.0, places=4)

    def test_stats_by_batch(self):
        CurveService.create_curve(base.curve_payload())
        CurveService.create_curve(
            base.curve_payload(cell_code="FC-TEST-000002", step_no=2)
        )

        stats = CurveService.stats_by_batch("BATCH-TEST-001")
        self.assertEqual(len(stats), 1)
        self.assertEqual(stats[0]["process_type"], "FORMATION")
        self.assertEqual(stats[0]["doc_count"], 2)
        self.assertEqual(stats[0]["cell_count"], 2)
        self.assertEqual(stats[0]["total_points"], 6)

    # ------------------------------------------------------------------
    # 更新 / 归档
    # ------------------------------------------------------------------
    def test_update_and_archive(self):
        curve = CurveService.create_curve(base.curve_payload())

        updated = CurveService.update_curve(
            curve["id"], {"step_name": "恒流充电-复测", "step_status": "COMPLETED"}
        )
        self.assertEqual(updated["modified_count"], 1)

        document = CurveService.get_by_id(curve["id"])
        self.assertEqual(document["step_name"], "恒流充电-复测")

        CurveService.archive_curve(curve["id"], reason="测试归档")
        self.assertEqual(CurveService.list_curves()["total"], 0)
        self.assertEqual(
            CurveService.list_curves(include_archived=True)["total"], 1
        )

    def test_update_without_fields_rejected(self):
        curve = CurveService.create_curve(base.curve_payload())
        with self.assertRaises(AppError) as ctx:
            CurveService.update_curve(curve["id"], {})
        self.assertEqual(ctx.exception.code, 4001)

    def test_missing_document_returns_404(self):
        with self.assertRaises(AppError) as ctx:
            CurveService.get_by_id("0123456789abcdef01234567")
        self.assertEqual(ctx.exception.code, 4004)

    def test_invalid_object_id_returns_400(self):
        with self.assertRaises(AppError) as ctx:
            CurveService.get_by_id("not-an-object-id")
        self.assertEqual(ctx.exception.code, 4000)


if __name__ == "__main__":
    unittest.main()
