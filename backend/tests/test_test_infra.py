"""测试基础设施安全保护测试（不访问 MongoDB）。"""

import unittest

from tests import base


class TestInfraSafetyTest(unittest.TestCase):
    def test_unique_test_database_name(self):
        self.assertTrue(base.TEST_DB.startswith(base.TEST_DB_PREFIX))
        self.assertNotEqual(base.TEST_DB, "battery_mes")
        self.assertNotEqual(base.TEST_DB, "battery_mes_unittest")

    def test_business_and_system_databases_rejected(self):
        for name in ("battery_mes", "admin", "local", "config", "", None):
            with self.assertRaises(RuntimeError):
                base.assert_safe_database(name)

    def test_non_test_database_rejected(self):
        with self.assertRaises(RuntimeError):
            base.assert_safe_database("some_other_database")

    def test_test_database_allowed(self):
        base.assert_safe_database(base.TEST_DB)


if __name__ == "__main__":
    unittest.main()
