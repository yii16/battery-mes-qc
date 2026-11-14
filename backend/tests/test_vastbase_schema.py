"""真实 Vastbase Schema 防回归（opt-in，只读）。

只有 RUN_VASTBASE_TESTS=1 且配置 VASTBASE_* 时才访问真库；
全部 SQL 为 information_schema / SELECT / EXPLAIN，无写入。
"""

import os
import unittest

from app.db.vastbase import vastbase
from app.config import settings
from app.services.production_service import ProductionService


RUN_VASTBASE_TESTS = os.getenv("RUN_VASTBASE_TESTS", "").strip() == "1"
skip = unittest.skipUnless(
    RUN_VASTBASE_TESTS and vastbase.is_configured(),
    "需要 RUN_VASTBASE_TESTS=1 且配置 VASTBASE_* 才执行只读 Schema 测试"
)


@skip
class VastbaseSchemaTest(unittest.TestCase):
    def test_inspections_model_id_belongs_to_order_table(self):
        rows = vastbase.query_all(
            "SELECT table_name, column_name "
            "FROM information_schema.columns "
            "WHERE table_name IN ('mes_cell_instance','mes_production_order') "
            "AND column_name = 'model_id'"
        )
        mapping = {row["table_name"]: row["column_name"] for row in rows}
        self.assertNotIn("mes_cell_instance", mapping)
        self.assertEqual(mapping.get("mes_production_order"), "model_id")

    def test_inspections_select_is_read_only_and_executable(self):
        # 只读：执行一次 limit 1 的真实 SELECT，不修改任何数据。
        result = ProductionService.list_inspections(1, 1)
        self.assertGreaterEqual(result["total"], 0)
        self.assertLessEqual(len(result["items"]), 1)

    def test_expected_indexes_exist(self):
        rows = vastbase.query_all(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = current_schema() "
            "AND indexname IN ("
            "'idx_inspection_cell_time','idx_inspection_stats',"
            "'idx_cell_batch_no','idx_order_batch_no',"
            "'uq_cell_final_inspection')"
        )
        names = {row["indexname"] for row in rows}
        self.assertEqual(names, {
            "idx_inspection_cell_time", "idx_inspection_stats",
            "idx_cell_batch_no", "idx_order_batch_no",
            "uq_cell_final_inspection"
        })


if __name__ == "__main__":
    unittest.main()
