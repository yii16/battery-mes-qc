"""T08–T11、T15 与 Outbox 生命周期的自动化测试。

隔离策略：
- MongoDB 使用 base.TEST_DB（每次运行唯一）；
- Vastbase 在 base.setup_test_db() 中被视为“未配置”，
  因此登记只会进入 outbox，不会访问共享真库；
- T15 的“引用保留”通过 outbox 任务保留 + 删除保护来验证；
  真实 Vastbase SQL 由 opt-in 的 test_vastbase_api/test_curve_ref_vastbase 覆盖。
"""

import hashlib
import json
import unittest
from unittest import mock

from bson import ObjectId

from tests import base

from app.core.errors import AppError
from app.db.indexes import CURVE_COLLECTION, OUTBOX_COLLECTION
from app.db.mongodb import mongodb
from app.services.curve_service import CurveService
from app.services.curve_ref_service import curve_ref_service, CurveRefService
from app.services.outbox_service import OutboxService


def setUpModule():
    base.setup_test_db()


def tearDownModule():
    base.teardown_test_db()


def digest(points):
    raw = json.dumps(points, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def independent_analysis(points):
    points = sorted(points, key=lambda p: p["elapsed_s"])
    n = len(points)
    v = [p["voltage_v"] for p in points]
    i = [p["current_a"] for p in points]
    t = [p["temperature_c"] for p in points]
    e = [p["elapsed_s"] for p in points]

    net = charge = discharge = 0.0
    for k in range(1, n):
        term = (i[k] + i[k - 1]) / 2.0 * (e[k] - e[k - 1]) / 3600.0
        net += term
        if i[k] + i[k - 1] > 0:
            charge += term
        elif i[k] + i[k - 1] < 0:
            discharge += term

    vmin = min(range(n), key=lambda x: (v[x], e[x]))
    vmax = max(range(n), key=lambda x: (v[x], -e[x]))
    tmin = min(range(n), key=lambda x: (t[x], e[x]))
    tmax = max(range(n), key=lambda x: (t[x], -e[x]))
    duration = e[-1] - e[0]

    return {
        "point_count": n,
        "duration_s": round(duration, 3),
        "sampling_interval_avg_ms": (
            round(duration * 1000 / (n - 1), 1) if n > 1 else 0.0
        ),
        "voltage": {
            "min_v": round(min(v), 4), "max_v": round(max(v), 4),
            "avg_v": round(sum(v) / n, 4),
            "min_at_s": round(e[vmin], 3),
            "max_at_s": round(e[vmax], 3)
        },
        "current": {
            "min_a": round(min(i), 3), "max_a": round(max(i), 3),
            "avg_a": round(sum(i) / n, 3)
        },
        "temperature": {
            "min_c": round(min(t), 2), "max_c": round(max(t), 2),
            "avg_c": round(sum(t) / n, 2),
            "min_at_s": round(e[tmin], 3),
            "max_at_s": round(e[tmax], 3)
        },
        "integral": {
            "charge_ah": round(charge, 4),
            "discharge_ah": abs(round(discharge, 4)),
            "net_ah": round(net, 4)
        }
    }


class CurveAcceptanceTest(unittest.TestCase):
    def setUp(self):
        base.clear_collections()

    def _create(self, **overrides):
        return CurveService.create_curve(base.curve_payload(**overrides))

    # ------------------------------------------------------------------
    # T08 分页与筛选
    # ------------------------------------------------------------------
    def test_t08_pagination_and_filters(self):
        for index in range(12):
            self._create(
                cell_code="FC-ACC-000001",
                batch_no="BATCH-ACC-001",
                bind_id=5001 if index < 6 else 5002,
                process_type="FORMATION" if index < 6 else "GRADING",
                step_no=index % 6 + 1
            )

        page = CurveService.list_curves(
            cell_code="FC-ACC-000001",
            batch_no="BATCH-ACC-001",
            include_archived=True,
            page=1,
            page_size=5
        )
        self.assertEqual(page["total"], 12)
        self.assertEqual(page["pages"], 3)

        ids = []
        for page_no in (1, 2, 3):
            data = CurveService.list_curves(
                cell_code="FC-ACC-000001",
                include_archived=True,
                page=page_no,
                page_size=5
            )
            ids.extend(item["id"] for item in data["items"])
        self.assertEqual(len(ids), 12)
        self.assertEqual(len(set(ids)), 12)

        self.assertEqual(
            CurveService.list_curves(
                cell_code="FC-ACC-000001",
                process_type="FORMATION"
            )["total"],
            6
        )
        self.assertEqual(
            CurveService.list_curves(
                cell_code="FC-ACC-000001", bind_id=5002
            )["total"],
            6
        )
        self.assertEqual(
            CurveService.list_curves(
                cell_code="FC-NOT-EXIST"
            )["total"],
            0
        )

        for item in page["items"]:
            self.assertNotIn("points", item)
            self.assertIn("point_count", item)

    # ------------------------------------------------------------------
    # T09 电芯工步追溯
    # ------------------------------------------------------------------
    def test_t09_cell_curve_trace(self):
        for step in range(1, 11):
            self._create(
                cell_code="FC-ACC-000002",
                batch_no="BATCH-ACC-001",
                bind_id=4100,
                process_type="FORMATION",
                step_no=step
            )
        for step in range(1, 9):
            self._create(
                cell_code="FC-ACC-000002",
                batch_no="BATCH-ACC-001",
                bind_id=4101,
                process_type="GRADING",
                step_no=step
            )

        data = CurveService.list_cell_curves(
            "FC-ACC-000002", include_analysis=True
        )
        self.assertEqual(data["total"], 18)
        self.assertEqual(
            [c["step_no"] for c in data["curves"]
             if c["process_type"] == "FORMATION"],
            list(range(1, 11))
        )
        self.assertEqual(
            [c["step_no"] for c in data["curves"]
             if c["process_type"] == "GRADING"],
            list(range(1, 9))
        )
        self.assertTrue(all(
            c["analysis"]["point_count"] == c["point_count"]
            for c in data["curves"]
        ))
        self.assertEqual(
            CurveService.list_cell_curves("FC-NOT-EXIST")["total"], 0
        )

    # ------------------------------------------------------------------
    # T10 详情与抽稀
    # ------------------------------------------------------------------
    def test_t10_detail_and_downsampling(self):
        points = [
            {
                "elapsed_s": float(i),
                "voltage_v": 3.0 + i * 0.0005,
                "current_a": 10.0,
                "temperature_c": 25.0
            }
            for i in range(256)
        ]
        created = self._create(points=points)
        doc = CurveService.get_by_id(created["id"])
        raw = mongodb.get_collection(CURVE_COLLECTION).find_one(
            {"_id": ObjectId(created["id"])}
        )
        original_digest = digest(raw["points"])

        self.assertEqual(len(doc["points"]), 256)
        self.assertFalse(doc["downsampled"])

        sampled = CurveService.get_by_id(
            created["id"], max_points=20
        )
        expected = raw["points"][::13]
        if expected[-1] is not raw["points"][-1]:
            expected = expected + [raw["points"][-1]]
        self.assertTrue(sampled["downsampled"])
        self.assertEqual(sampled["stride"], 13)
        self.assertEqual(sampled["points"], expected)
        self.assertEqual(sampled["points"][0], raw["points"][0])
        self.assertEqual(sampled["points"][-1], raw["points"][-1])

        full = CurveService.get_by_id(created["id"], max_points=0)
        self.assertEqual(full["points"], raw["points"])
        self.assertEqual(
            digest(raw["points"]), original_digest
        )

    # ------------------------------------------------------------------
    # T11 分析与统计
    # ------------------------------------------------------------------
    def test_t11_analysis_matches_independent_calculation(self):
        created = self._create()
        raw = mongodb.get_collection(CURVE_COLLECTION).find_one(
            {"_id": ObjectId(created["id"])}
        )
        expected = independent_analysis(raw["points"])
        actual = CurveService.analyze(created["id"])["analysis"]
        self.assertEqual(actual, expected)

    def test_t11_stats_excludes_archived(self):
        first = self._create(
            cell_code="FC-ACC-000003", batch_no="BATCH-ACC-001"
        )
        self._create(
            cell_code="FC-ACC-000004",
            bind_id=5003,
            batch_no="BATCH-ACC-001"
        )
        before = CurveService.stats_by_batch("BATCH-ACC-001")
        self.assertEqual(before[0]["doc_count"], 2)

        CurveService.archive_curve(first["id"], reason="stats-test")
        after = CurveService.stats_by_batch("BATCH-ACC-001")
        self.assertEqual(after[0]["doc_count"], 1)

    # ------------------------------------------------------------------
    # T15 归档与引用保留
    # ------------------------------------------------------------------
    def test_t15_archive_keeps_reference_intent_and_data(self):
        created = self._create(cell_code="FC-ACC-000005")
        registration = curve_ref_service.register_by_id(created["id"])
        self.assertEqual(registration["status"], "queued")
        task_before = OutboxService.get_by_doc(created["id"])
        self.assertEqual(task_before["status"], "PENDING")

        raw_before = mongodb.get_collection(CURVE_COLLECTION).find_one(
            {"_id": ObjectId(created["id"])}
        )
        points_hash = digest(raw_before["points"])

        archived = CurveService.archive_curve(
            created["id"], reason="T15_ARCHIVE_ACCEPTANCE_TEST"
        )
        self.assertTrue(archived["archived"])

        raw_after = mongodb.get_collection(CURVE_COLLECTION).find_one(
            {"_id": ObjectId(created["id"])}
        )
        self.assertTrue(raw_after["is_archived"])
        self.assertEqual(
            raw_after["archive_reason"], "T15_ARCHIVE_ACCEPTANCE_TEST"
        )
        self.assertEqual(digest(raw_after["points"]), points_hash)

        self.assertEqual(
            CurveService.list_curves(cell_code="FC-ACC-000005")["total"], 0
        )
        self.assertEqual(
            CurveService.list_curves(
                cell_code="FC-ACC-000005", include_archived=True
            )["total"],
            1
        )
        detail = CurveService.get_by_id(created["id"], max_points=0)
        self.assertTrue(detail["is_archived"])
        self.assertEqual(detail["points"], raw_after["points"])

        # 归档不清理引用登记意图；删除保护仍然生效
        self.assertEqual(
            OutboxService.get_by_doc(created["id"])["status"], "PENDING"
        )
        with self.assertRaises(AppError) as ctx:
            curve_ref_service.assert_deletable(
                CurveService.get_meta(created["id"])
            )
        self.assertEqual(ctx.exception.code, 4006)

        first_archived_at = raw_after["archived_at"]
        CurveService.archive_curve(created["id"], reason="repeat")
        raw_repeat = mongodb.get_collection(CURVE_COLLECTION).find_one(
            {"_id": ObjectId(created["id"])}
        )
        self.assertGreaterEqual(raw_repeat["archived_at"], first_archived_at)
        self.assertEqual(
            mongodb.get_collection(CURVE_COLLECTION).count_documents(
                {"cell_code": "FC-ACC-000005"}
            ),
            1
        )


class OutboxLifecycleTest(unittest.TestCase):
    def setUp(self):
        base.clear_collections()

    def test_outbox_pending_done_failed_lifecycle(self):
        doc_id = "6af5" + "0" * 20
        task = OutboxService.enqueue(
            {"mongo_doc_id": doc_id, "cell_code": "FC-OUTBOX-1"},
            "initial failure"
        )
        self.assertEqual(task["status"], "PENDING")
        self.assertEqual(task["attempt_count"], 0)
        self.assertIsNotNone(task["next_retry_at"])

        OutboxService.mark_done(doc_id, curve_ref_id=101)
        done = OutboxService.get_by_doc(doc_id)
        self.assertEqual(done["status"], "DONE")
        self.assertEqual(done["curve_ref_id"], 101)
        self.assertIsNotNone(done["completed_at"])

        # 重新入队应回到 PENDING 并清掉完成标记
        again = OutboxService.enqueue(
            {"mongo_doc_id": doc_id, "cell_code": "FC-OUTBOX-1"},
            "re-enqueue"
        )
        self.assertEqual(again["status"], "PENDING")
        self.assertIsNone(again.get("completed_at"))
        self.assertIsNone(again.get("curve_ref_id"))

        first_failure = OutboxService.record_failure(
            doc_id, "retry failed", max_attempts=2
        )
        self.assertEqual(first_failure["status"], "PENDING")
        self.assertEqual(first_failure["attempt_count"], 1)
        self.assertGreater(
            first_failure["next_retry_at"], first_failure["updated_at"]
        )

        second_failure = OutboxService.record_failure(
            doc_id, "still failed", max_attempts=2
        )
        self.assertEqual(second_failure["status"], "FAILED")
        self.assertEqual(second_failure["attempt_count"], 2)
        self.assertEqual(OutboxService.pending_count(), 0)
        self.assertEqual(OutboxService.failed_count(), 1)

    def test_retry_pending_success_marks_done(self):
        created = CurveService.create_curve(base.curve_payload())
        OutboxService.enqueue(
            CurveService.get_meta(created["id"]), "simulate failure"
        )

        def fake_upsert(**kwargs):
            return {
                "curve_ref_id": 999,
                "mongo_doc_id": kwargs["mongo_doc_id"],
                "bind_id": kwargs["bind_id"],
                "process_type": kwargs["process_type"],
                "step_no": kwargs["step_no"],
                "curve_status": "AVAILABLE",
                "created": True
            }

        with mock.patch.object(
            curve_ref_service, "_require_vastbase", return_value=None
        ), mock.patch.object(
            CurveRefService, "_upsert_reference", staticmethod(fake_upsert)
        ):
            result = curve_ref_service.retry_pending(limit=10)

        self.assertEqual(result["attempted"], 1)
        self.assertEqual(result["succeeded"], 1)
        self.assertEqual(result["failed"], 0)
        task = OutboxService.get_by_doc(created["id"])
        self.assertEqual(task["status"], "DONE")
        self.assertEqual(task["curve_ref_id"], 999)

    def test_retry_pending_failure_stays_pending(self):
        created = CurveService.create_curve(base.curve_payload())
        OutboxService.enqueue(
            CurveService.get_meta(created["id"]), "simulate failure"
        )

        def failing_upsert(**kwargs):
            raise AppError(5031, "Vastbase unavailable", http_status=503)

        with mock.patch.object(
            curve_ref_service, "_require_vastbase", return_value=None
        ), mock.patch.object(
            CurveRefService, "_upsert_reference", staticmethod(failing_upsert)
        ):
            result = curve_ref_service.retry_pending(limit=10)

        self.assertEqual(result["attempted"], 1)
        self.assertEqual(result["succeeded"], 0)
        self.assertEqual(result["failed"], 1)
        task = OutboxService.get_by_doc(created["id"])
        self.assertEqual(task["status"], "PENDING")
        self.assertEqual(task["attempt_count"], 1)
        self.assertGreater(task["next_retry_at"], task["updated_at"])


if __name__ == "__main__":
    unittest.main()
