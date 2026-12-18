"""看板 KPI / 分选明细 / 工单列表 Service 测试（Fake Vastbase）。"""

import unittest
from unittest import mock

from app.core.errors import AppError
from app.db.vastbase import vastbase
from app.services.dashboard_service import DashboardService
from app.services.production_service import ProductionService


class DashboardSummaryTest(unittest.TestCase):
    def _row(self, inspected, qualified, unqualified,
             a=0, b=0, c=0, reject=0):
        return {
            "inspected_count": inspected,
            "qualified_count": qualified,
            "unqualified_count": unqualified,
            "grade_a_count": a,
            "grade_b_count": b,
            "grade_c_count": c,
            "reject_count": reject
        }

    def _patch(self, total_cells, row, batch_exists=True):
        def fake_query_one(sql, params=None):
            if "mes_production_batch" in sql:
                return {"ok": 1} if batch_exists else None
            if "inspected_count" in sql:
                return row
            if "FROM mes_cell_instance c" in sql:
                return {"c": total_cells}
            raise AssertionError("unexpected SQL: %s" % sql)

        return mock.patch.object(
            vastbase, "query_one", side_effect=fake_query_one
        )

    def test_global_summary_rates_and_distribution(self):
        with self._patch(
            100,
            self._row(90, 85, 5, a=70, b=15, c=3, reject=2)
        ):
            result = DashboardService.summary()

        self.assertIsNone(result["batch_no"])
        self.assertEqual(result["total_cells"], 100)
        self.assertEqual(result["inspected_count"], 90)
        self.assertEqual(result["qualified_count"], 85)
        self.assertEqual(result["unqualified_count"], 5)
        self.assertEqual(result["qualified_rate_pct"], 94.44)
        self.assertEqual(result["defect_rate_pct"], 5.56)
        self.assertEqual(
            result["grade_distribution"],
            {"A": 70, "B": 15, "C": 3, "REJECT": 2}
        )

    def test_batch_summary(self):
        with self._patch(10, self._row(10, 10, 0, a=10)):
            result = DashboardService.summary("BATCH-1")

        self.assertEqual(result["batch_no"], "BATCH-1")
        self.assertEqual(result["total_cells"], 10)
        self.assertEqual(result["qualified_rate_pct"], 100.0)
        self.assertEqual(result["defect_rate_pct"], 0.0)
        self.assertEqual(result["grade_distribution"]["A"], 10)

    def test_empty_inspections_zero_rates(self):
        with self._patch(20, self._row(0, 0, 0)):
            result = DashboardService.summary()

        self.assertEqual(result["total_cells"], 20)
        self.assertEqual(result["inspected_count"], 0)
        self.assertEqual(result["qualified_rate_pct"], 0.0)
        self.assertEqual(result["defect_rate_pct"], 0.0)
        self.assertEqual(
            result["grade_distribution"],
            {"A": 0, "B": 0, "C": 0, "REJECT": 0}
        )

    def test_all_unqualified(self):
        with self._patch(5, self._row(5, 0, 5, c=5)):
            result = DashboardService.summary()

        self.assertEqual(result["qualified_rate_pct"], 0.0)
        self.assertEqual(result["defect_rate_pct"], 100.0)
        self.assertEqual(result["grade_distribution"]["C"], 5)

    def test_demo_distribution_matches_view(self):
        # A 提供的演示数据预期：A/B/C/REJECT = 48111/48870/670/2349
        with self._patch(
            100000,
            self._row(
                100000, 96981, 3019,
                a=48111, b=48870, c=670, reject=2349
            )
        ):
            result = DashboardService.summary()

        self.assertEqual(result["total_cells"], 100000)
        self.assertEqual(result["inspected_count"], 100000)
        self.assertEqual(result["qualified_count"], 96981)
        self.assertEqual(result["unqualified_count"], 3019)
        self.assertEqual(result["qualified_rate_pct"], 96.98)
        self.assertEqual(result["defect_rate_pct"], 3.02)
        self.assertEqual(
            result["grade_distribution"],
            {"A": 48111, "B": 48870, "C": 670, "REJECT": 2349}
        )

    def test_pending_not_counted_as_grade(self):
        # 模拟 101 条最终检测中 1 条仍为 PENDING：
        # inspected_count 包含它，但四档合计不包含，PENDING 不是正常档位。
        with self._patch(
            200,
            self._row(
                101, 100, 1,
                a=90, b=10, c=0, reject=0
            )
        ):
            result = DashboardService.summary()

        self.assertEqual(result["inspected_count"], 101)
        self.assertEqual(
            sum(result["grade_distribution"].values()), 100
        )
        self.assertNotIn("PENDING", result["grade_distribution"])

    def test_unknown_batch_returns_404(self):
        with self._patch(0, self._row(0, 0, 0), batch_exists=False):
            with self.assertRaises(AppError) as ctx:
                DashboardService.summary("BATCH-NOT-EXIST")
        self.assertEqual(ctx.exception.code, 4004)


class InspectionQueryTest(unittest.TestCase):
    def test_filters_pagination_and_fields(self):
        items = [{
            "result_id": 1,
            "cell_code": "FC-000001",
            "batch_no": "BATCH-1",
            "order_no": "MO-1",
            "model_id": "MODEL-LFP-280A",
            "inspection_no": 1,
            "actual_capacity": 100.2,
            "ocv1_voltage": 3.3,
            "ocv2_voltage": 3.29,
            "acir_value": 1.5,
            "calculated_k_val": 0.2,
            "allocated_grade": "A",
            "is_qualified": True,
            "disposal_action": "PASS",
            "is_final": True,
            "rule_id": "RULE-A",
            "inspected_by": "USER-1",
            "inspected_time": "2026-11-12T10:00:00"
        }]

        with mock.patch.object(
            vastbase, "query_one", return_value={"c": 5}
        ) as count_mock, mock.patch.object(
            vastbase, "query_all", return_value=items
        ) as items_mock:
            result = ProductionService.list_inspections(
                2, 2, batch_no="BATCH-1", cell_code="FC-000001",
                allocated_grade="A", is_final=True
            )

        self.assertEqual(result["total"], 5)
        self.assertEqual(result["page"], 2)
        self.assertEqual(result["page_size"], 2)
        self.assertEqual(result["pages"], 3)
        self.assertEqual(result["items"], items)

        count_sql, count_params = count_mock.call_args.args
        self.assertIn("c.batch_no = %s", count_sql)
        self.assertIn("i.cell_code = %s", count_sql)
        self.assertIn("i.allocated_grade = %s", count_sql)
        self.assertIn("i.is_final = %s", count_sql)
        self.assertEqual(count_params, ["BATCH-1", "FC-000001", "A", True])

        _, item_params = items_mock.call_args.args
        self.assertEqual(item_params[-2:], [2, 2])

    def test_default_order_and_history(self):
        with mock.patch.object(
            vastbase, "query_one", return_value={"c": 2}
        ), mock.patch.object(
            vastbase, "query_all", return_value=[
                {"result_id": 2, "is_final": True},
                {"result_id": 1, "is_final": False}
            ]
        ) as items_mock:
            result = ProductionService.list_inspections(1, 20)

        self.assertEqual(result["total"], 2)
        sql, _ = items_mock.call_args.args
        self.assertIn("ORDER BY i.inspected_time DESC", sql)
        self.assertNotIn("i.is_final = %s", sql)

    def test_inspections_uses_order_model_id(self):
        # BUG-06 防回归：mes_cell_instance 没有 model_id，必须引用 o.model_id
        with mock.patch.object(
            vastbase, "query_one", return_value={"c": 0}
        ), mock.patch.object(
            vastbase, "query_all", return_value=[]
        ) as items_mock:
            ProductionService.list_inspections(1, 1)

        sql, _ = items_mock.call_args.args
        self.assertIn("o.model_id", sql)
        self.assertNotIn("c.model_id", sql)

    def test_pending_filter_is_exposed(self):
        with mock.patch.object(
            vastbase, "query_one", return_value={"c": 1}
        ), mock.patch.object(
            vastbase, "query_all", return_value=[{"allocated_grade": "PENDING"}]
        ) as items_mock:
            ProductionService.list_inspections(
                1, 20, allocated_grade="PENDING", is_final=True
            )

        _, params = items_mock.call_args.args
        self.assertEqual(params[:-2], ["PENDING", True])

    def test_empty_result(self):
        with mock.patch.object(
            vastbase, "query_one", return_value={"c": 0}
        ), mock.patch.object(vastbase, "query_all", return_value=[]):
            result = ProductionService.list_inspections(1, 20)

        self.assertEqual(result["total"], 0)
        self.assertEqual(result["pages"], 0)
        self.assertEqual(result["items"], [])


class OrderQueryTest(unittest.TestCase):
    def test_filters_and_computed_quantity(self):
        item = {
            "order_id": "ORDER-MO-1",
            "order_no": "MO-1",
            "batch_no": "BATCH-1",
            "model_id": "MODEL-LFP-280A",
            "target_quantity": 100,
            "order_status": "DONE",
            "start_time": "2026-11-12T09:00:00",
            "finish_time": "2026-11-12T18:00:00",
            "created_at": "2026-11-12T08:00:00",
            "cell_count": 100,
            "completed_quantity": 98
        }

        with mock.patch.object(
            vastbase, "query_one", return_value={"c": 1}
        ) as count_mock, mock.patch.object(
            vastbase, "query_all", return_value=[item]
        ):
            result = ProductionService.list_orders(
                1, 20, batch_no="BATCH-1", order_status="DONE"
            )

        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["completed_quantity"], 98)
        self.assertEqual(result["items"][0]["cell_count"], 100)
        count_sql, count_params = count_mock.call_args.args
        self.assertIn("o.batch_no = %s", count_sql)
        self.assertIn("o.order_status = %s", count_sql)
        self.assertEqual(count_params, ["BATCH-1", "DONE"])

    def test_empty_result(self):
        with mock.patch.object(
            vastbase, "query_one", return_value={"c": 0}
        ), mock.patch.object(vastbase, "query_all", return_value=[]):
            result = ProductionService.list_orders(1, 20)

        self.assertEqual(result["total"], 0)
        self.assertEqual(result["items"], [])

    def test_nonexistent_batch_returns_empty_page(self):
        with mock.patch.object(
            vastbase, "query_one", return_value={"c": 0}
        ), mock.patch.object(vastbase, "query_all", return_value=[]):
            result = ProductionService.list_orders(
                1, 20, batch_no="BATCH-NOT-EXIST"
            )

        self.assertEqual(result["total"], 0)
        self.assertEqual(result["pages"], 0)
        self.assertEqual(result["items"], [])


if __name__ == "__main__":
    unittest.main()
