"""新增业务查询接口的 HTTP 层测试（Fake Service，不访问 Vastbase）。"""

import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

import uvicorn

from tests import base

from app.core.errors import not_found
from app.services.dashboard_service import DashboardService
from app.services.production_service import ProductionService


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


def _page(items, total, page=1, page_size=20):
    pages = (total + page_size - 1) // page_size if total else 0
    return {
        "total": total, "page": page,
        "page_size": page_size, "pages": pages, "items": items
    }


class BusinessQueryApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.main import app

        config = uvicorn.Config(
            app, host="127.0.0.1", port=0,
            log_level="warning", lifespan="on"
        )
        cls.server = uvicorn.Server(config)
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        deadline = time.time() + 30
        while not cls.server.started and time.time() < deadline:
            time.sleep(0.05)
        if not cls.server.started:
            raise RuntimeError("uvicorn 未能启动")
        cls.port = cls.server.servers[0].sockets[0].getsockname()[1]
        cls.base_url = "http://127.0.0.1:%d" % cls.port

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(timeout=10)

    def _get(self, path):
        request = urllib.request.Request(self.base_url + path)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_dashboard_summary_batch_and_global(self):
        summary = {
            "batch_no": "BATCH-1", "total_cells": 100,
            "inspected_count": 90, "qualified_count": 85,
            "unqualified_count": 5, "qualified_rate_pct": 94.44,
            "defect_rate_pct": 5.56,
            "grade_distribution": {"A": 70, "B": 15, "C": 3, "REJECT": 2}
        }
        with mock.patch.object(
            DashboardService, "summary", return_value=summary
        ) as service:
            status, payload = self._get(
                "/api/dashboard/summary?batch_no=BATCH-1"
            )
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"], summary)
        service.assert_called_once_with("BATCH-1")

        with mock.patch.object(
            DashboardService, "summary", return_value=summary
        ) as service:
            status, _ = self._get("/api/dashboard/summary")
        self.assertEqual(status, 200)
        service.assert_called_once_with(None)

    def test_dashboard_summary_not_found(self):
        with mock.patch.object(
            DashboardService, "summary",
            side_effect=not_found("批次不存在")
        ):
            status, payload = self._get(
                "/api/dashboard/summary?batch_no=NOT-EXIST"
            )
        self.assertEqual(status, 404)
        self.assertEqual(payload["code"], 4004)

    def test_inspections_filters_and_pagination(self):
        data = _page([{"cell_code": "FC-1", "allocated_grade": "A"}], 5, 2, 2)
        with mock.patch.object(
            ProductionService, "list_inspections", return_value=data
        ) as service:
            status, payload = self._get(
                "/api/inspections?batch_no=BATCH-1&cell_code=FC-1"
                "&allocated_grade=A&is_final=true&page=2&page_size=2"
            )
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"], data)
        service.assert_called_once_with(
            2, 2, "BATCH-1", "FC-1", "A", True
        )

    def test_inspections_pending_filter(self):
        data = _page([{"cell_code": "FC-PENDING", "allocated_grade": "PENDING"}], 1)
        with mock.patch.object(
            ProductionService, "list_inspections", return_value=data
        ) as service:
            status, payload = self._get(
                "/api/inspections?allocated_grade=PENDING&is_final=true"
            )
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"], data)
        service.assert_called_once_with(
            1, 20, None, None, "PENDING", True
        )

    def test_inspections_empty(self):
        data = _page([], 0)
        with mock.patch.object(
            ProductionService, "list_inspections", return_value=data
        ):
            status, payload = self._get("/api/inspections?batch_no=EMPTY")
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["total"], 0)
        self.assertEqual(payload["data"]["items"], [])

    def test_orders_filters_and_pagination(self):
        data = _page([{
            "order_id": "ORDER-MO-1", "order_no": "MO-1",
            "batch_no": "BATCH-1", "model_id": "MODEL-LFP-280A",
            "target_quantity": 100, "completed_quantity": 98,
            "order_status": "DONE"
        }], 1)
        with mock.patch.object(
            ProductionService, "list_orders", return_value=data
        ) as service:
            status, payload = self._get(
                "/api/orders?batch_no=BATCH-1&order_status=DONE"
                "&page=1&page_size=20"
            )
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"], data)
        service.assert_called_once_with(1, 20, "BATCH-1", "DONE")

    def test_orders_nonexistent_batch_empty(self):
        data = _page([], 0)
        with mock.patch.object(
            ProductionService, "list_orders", return_value=data
        ):
            status, payload = self._get(
                "/api/orders?batch_no=BATCH-NOT-EXIST"
            )
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["total"], 0)
        self.assertEqual(payload["data"]["items"], [])

    def test_invalid_query_parameters(self):
        for path in (
            "/api/inspections?allocated_grade=Z",
            "/api/inspections?page=0",
            "/api/inspections?page_size=201",
            "/api/orders?order_status=BAD",
            "/api/orders?page=-1",
        ):
            status, payload = self._get(path)
            self.assertEqual(status, 422, msg=path)
            self.assertEqual(payload["code"], 4001, msg=path)


if __name__ == "__main__":
    unittest.main()
