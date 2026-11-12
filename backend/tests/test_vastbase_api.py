"""Vastbase 业务接口测试（A 负责）。

说明：
- **默认全部跳过**；只有显式设置 `RUN_VASTBASE_TESTS=1` 且配置了
  `VASTBASE_*` 才执行，避免普通回归误写共享真库；
- 真库测试使用 TST- 前缀数据并在结束时清理；审计日志由触发器产生，不做清理；
- 风格与 B 一致：标准库 unittest，PYTHONPATH=backend 下运行。
"""

import os
import unittest

from app.core.errors import AppError
from app.db.vastbase import vastbase
from app.services.base_data_service import BaseDataService
from app.services.dashboard_service import DashboardService
from app.services.production_service import ProductionService

RUN_VASTBASE_TESTS = os.getenv("RUN_VASTBASE_TESTS", "").strip() == "1"

# 默认跳过；必须显式开启真库写入测试
skip_no_vastbase = unittest.skipUnless(
    RUN_VASTBASE_TESTS and vastbase.is_configured(),
    "需要设置 RUN_VASTBASE_TESTS=1 且配置 VASTBASE_* 才执行真库测试"
)

MODEL_ID = "TST-MODEL-001"
RULE_ID = "TST-RULE-A"
BATCH_NO = "TST-BATCH-001"
ORDER_NO = "MO-TST-001"
ORDER_ID = "ORDER-MO-TST-001"
CELL_CODE = "TST-CELL-000001"
USER_ID = "USER-001"  # db10 已初始化的业务用户；不存在时退化为 NULL 身份


def _has_qc_user() -> bool:
    if not vastbase.is_configured():
        return False
    return vastbase.query_one(
        "SELECT 1 FROM sys_user WHERE user_id = %s", (USER_ID,)
    ) is not None


@skip_no_vastbase
class VastbaseBusinessTest(unittest.TestCase):
    """主数据 → 工单状态机 → 上架生命周期 → 复测分选 → 追溯 全链路。"""

    @classmethod
    def setUpClass(cls):
        cls.user_id = USER_ID if _has_qc_user() else None

        # 测试主数据（幂等：先清残留）
        cls._cleanup()
        BaseDataService.create_model({
            "model_id": MODEL_ID,
            "model_name": "测试型号-勿删",
            "nominal_capacity": 10.0,
            "nominal_voltage": 3.7,
            "charge_cutoff_voltage": 4.2,
            "discharge_cutoff_volt": 3.0,
            "max_acir_threshold": 5.0
        })
        BaseDataService.create_rule({
            "rule_id": RULE_ID,
            "model_id": MODEL_ID,
            "grade_name": "A",
            "min_capacity": 5.0,          # 容量 1 的复测记录将不命中 -> REJECT
            "max_capacity": 10000.0,
            "max_acir": 999.0,
            "max_k_value": 999.0,
            "priority": 10
        })
        BaseDataService.create_batch({
            "batch_no": BATCH_NO,
            "model_id": MODEL_ID,
            "planned_quantity": 10
        })
        ProductionService.create_order({
            "order_no": ORDER_NO,
            "batch_no": BATCH_NO,
            "model_id": MODEL_ID,
            "target_quantity": 10
        }, cls.user_id)
        vastbase.execute(
            """INSERT INTO mes_cell_instance (cell_code, order_id, batch_no)
               VALUES (%s,%s,%s)""",
            (CELL_CODE, ORDER_ID, BATCH_NO)
        )
        cls.channel_id = vastbase.query_one(
            "SELECT channel_id FROM equ_cabinet_channel "
            "WHERE channel_status = 'NORMAL' ORDER BY channel_id LIMIT 1"
        )["channel_id"]

    @classmethod
    def tearDownClass(cls):
        cls._cleanup()

    @staticmethod
    def _cleanup():
        """按外键逆序清理 TST- 前缀测试数据（可重复执行）。"""
        if not RUN_VASTBASE_TESTS or not vastbase.is_configured():
            return
        vastbase.execute(
            "DELETE FROM qms_inspection_result WHERE cell_code LIKE 'TST-%'")
        vastbase.execute(
            "DELETE FROM mes_process_curve_ref WHERE bind_id IN "
            "(SELECT bind_id FROM mes_channel_bind_log WHERE cell_code LIKE 'TST-%')")
        vastbase.execute(
            "DELETE FROM mes_channel_bind_log WHERE cell_code LIKE 'TST-%'")
        vastbase.execute("DELETE FROM mes_cell_instance WHERE cell_code LIKE 'TST-%'")
        vastbase.execute("DELETE FROM mes_production_order WHERE order_id LIKE 'ORDER-MO-TST-%'")
        vastbase.execute("DELETE FROM mes_production_batch WHERE batch_no = %s", (BATCH_NO,))
        vastbase.execute("DELETE FROM qms_sorting_rule WHERE rule_id = %s", (RULE_ID,))
        vastbase.execute("DELETE FROM base_cell_model WHERE model_id = %s", (MODEL_ID,))

    # ------------------------------------------------------------------
    def test_01_model_duplicate_conflict(self):
        with self.assertRaises(AppError) as ctx:
            BaseDataService.create_model({
                "model_id": MODEL_ID,
                "model_name": "重复型号",
                "nominal_capacity": 1,
                "nominal_voltage": 3.7,
                "charge_cutoff_voltage": 4.2,
                "discharge_cutoff_volt": 3.0,
                "max_acir_threshold": 1
            })
        self.assertEqual(ctx.exception.code, 4009)

    def test_02_order_state_machine(self):
        # CREATED -> RELEASED -> PROD -> DONE 全链
        row = ProductionService.release_order(ORDER_ID, self.user_id)
        self.assertEqual(row["order_status"], "RELEASED")
        row = ProductionService.start_order(ORDER_ID, self.user_id)
        self.assertIsNotNone(row["start_time"])   # start_time 在 PROD 时由触发器写入
        row = ProductionService.finish_order(ORDER_ID, self.user_id)
        self.assertEqual(row["order_status"], "DONE")
        self.assertIsNotNone(row["finish_time"])

        # 触发器拒绝非法流转：DONE 后再 release 应被数据库拒绝
        with self.assertRaises(AppError) as ctx:
            ProductionService.release_order(ORDER_ID, self.user_id)
        self.assertEqual(ctx.exception.code, 4000)

    def test_03_order_status_mismatch(self):
        # CREATED 状态直接 finish -> 业务校验 400（状态不匹配）
        vastbase.execute(
            """INSERT INTO mes_production_order
               (order_id, order_no, batch_no, model_id, target_quantity)
               VALUES ('ORDER-MO-TST-002','MO-TST-002',%s,%s,1)""",
            (BATCH_NO, MODEL_ID)
        )
        try:
            with self.assertRaises(AppError) as ctx:
                ProductionService.finish_order("ORDER-MO-TST-002", self.user_id)
            self.assertEqual(ctx.exception.code, 4000)
        finally:
            vastbase.execute(
                "DELETE FROM mes_production_order WHERE order_id = 'ORDER-MO-TST-002'")

    def test_04_bind_lifecycle_and_conflict(self):
        bind = ProductionService.create_bind({
            "cell_code": CELL_CODE,
            "channel_id": self.channel_id,
            "process_type": "FORMATION"
        }, self.user_id)
        self.assertEqual(bind["cell_step"], "FORMATION")

        # 同电芯同工序重复上架 -> 4009（部分唯一索引）
        with self.assertRaises(AppError) as ctx:
            ProductionService.create_bind({
                "cell_code": CELL_CODE,
                "channel_id": self.channel_id,
                "process_type": "FORMATION"
            }, self.user_id)
        self.assertEqual(ctx.exception.code, 4009)

        # 化成下机 -> AGING
        done = ProductionService.complete_bind(bind["bind_id"], self.user_id)
        self.assertIsNotNone(done["end_time"])

        # 分容上架要求 AGING，并推进到 GRADING
        bind2 = ProductionService.create_bind({
            "cell_code": CELL_CODE,
            "channel_id": self.channel_id,
            "process_type": "GRADING"
        }, self.user_id)
        self.assertEqual(bind2["cell_step"], "GRADING")
        ProductionService.complete_bind(bind2["bind_id"], self.user_id)
        self.bind_ids = [bind["bind_id"], bind2["bind_id"]]

    def test_05_inspection_retest_and_sorting(self):
        # 依赖 04 的生命周期推进；unittest 按字典序执行，04 在 05 之前
        first = ProductionService.add_inspection({
            "cell_code": CELL_CODE,
            "actual_capacity": 10.0,     # 命中规则 TST-RULE-A -> A/PASS
            "ocv1_voltage": 3.7, "ocv2_voltage": 3.695,
            "acir_value": 1.0, "calculated_k_val": 0.2
        }, self.user_id)
        self.assertEqual(first["result"]["allocated_grade"], "A")
        self.assertEqual(first["result"]["disposal_action"], "PASS")

        second = ProductionService.add_inspection({
            "cell_code": CELL_CODE,
            "actual_capacity": 1.0,      # 不命中任何规则 -> REJECT/SCRAP
            "ocv1_voltage": 3.7, "ocv2_voltage": 3.695,
            "acir_value": 1.0, "calculated_k_val": 0.2
        }, self.user_id)
        self.assertEqual(second["inspection_no"], 2)
        self.assertEqual(second["result"]["allocated_grade"], "REJECT")
        self.assertEqual(second["result"]["disposal_action"], "SCRAP")

        history = vastbase.query_all(
            "SELECT inspection_no, is_final FROM qms_inspection_result "
            "WHERE cell_code = %s ORDER BY inspection_no",
            (CELL_CODE,)
        )
        self.assertEqual([r["is_final"] for r in history], [False, True])

        # 电芯分选后状态为 SORTED（fn_apply_sorting 推进）
        step = vastbase.query_one(
            "SELECT current_step FROM mes_cell_instance WHERE cell_code = %s",
            (CELL_CODE,)
        )["current_step"]
        self.assertEqual(step, "SORTED")

    def test_06_trace_structure(self):
        trace = ProductionService.cell_trace(CELL_CODE)
        self.assertEqual(trace["cell"]["cell_code"], CELL_CODE)
        self.assertEqual(len(trace["inspections"]), 2)
        self.assertEqual(len(trace["binds"]), 2)
        self.assertTrue(all("curve_refs" in b for b in trace["binds"]))

    def test_07_cells_list_requires_filter(self):
        with self.assertRaises(AppError) as ctx:
            ProductionService.list_cells(1, 20)
        self.assertEqual(ctx.exception.code, 4000)

    def test_08_dashboard_reads(self):
        # 全部读视图/表，不抛异常即视为通过
        quality = ProductionService.batch_quality(BATCH_NO)
        self.assertEqual(quality["batch_no"], BATCH_NO)
        self.assertIsInstance(DashboardService.daily(10), list)
        self.assertIsInstance(DashboardService.cabinets(), list)
        self.assertIsInstance(DashboardService.defect_list(10), list)
        material = DashboardService.ai_material(BATCH_NO)
        self.assertEqual(material["scope"], BATCH_NO)
        self.assertTrue(any(g["grade"] == "REJECT"
                            for g in material["grade_distribution"]))


if __name__ == "__main__":
    unittest.main()
