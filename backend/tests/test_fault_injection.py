"""故障注入测试：独立 MongoDB 数据库 + 独立 API 进程。

- 不读写共享 Vastbase：只在子进程设置 `VASTBASE_PORT=1`；
- 不使用共享 MongoDB：使用唯一 `battery_mes_unittest_fault_*` 数据库，
  测试结束删除；
- 不影响 8000 上正在运行的服务。
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from pymongo import MongoClient

PROJECT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = PROJECT_DIR / "backend"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings  # noqa: E402
from tests import base as test_base  # noqa: E402

FAULT_DB = "battery_mes_unittest_fault_%s" % uuid.uuid4().hex[:10]
FAULT_DB_PREFIX = "battery_mes_unittest_fault_"


def _free_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


def _get(url):
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.status, json.loads(response.read())


def _post(url, body):
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


class FaultInjectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_base.assert_safe_database(FAULT_DB)

    def test_vastbase_unavailable_queues_outbox(self):
        port = _free_port()
        base_url = "http://127.0.0.1:%d" % port
        log_path = os.path.join(
            tempfile.gettempdir(), "battery_fault_%s.log" % port
        )
        log = open(log_path, "w", encoding="utf-8")
        env = os.environ.copy()
        env["MONGODB_DATABASE"] = FAULT_DB
        env["VASTBASE_PORT"] = "1"
        env["PYTHONPATH"] = str(BACKEND_DIR)
        env["PYTHONIOENCODING"] = "utf-8"

        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app",
             "--host", "127.0.0.1", "--port", str(port),
             "--log-level", "warning"],
            cwd=str(PROJECT_DIR), env=env,
            stdout=log, stderr=subprocess.STDOUT,
        )

        try:
            health = None
            for _ in range(120):
                if proc.poll() is not None:
                    break
                try:
                    status, payload = _get(base_url + "/api/health")
                    if status == 200:
                        health = payload
                        break
                except Exception:
                    pass
                time.sleep(1)

            self.assertIsNotNone(
                health, "8001 故障进程未启动，日志：%s" % log_path
            )
            data = health["data"]
            self.assertEqual(data["mongodb"]["status"], "connected")
            self.assertNotEqual(
                data["vastbase"]["status"], "connected",
                "故障注入未生效：Vastbase 仍可连接"
            )

            status, created = _post(
                base_url + "/api/curves",
                {
                    "cell_code": "FC-FAULT-000001",
                    "batch_no": "BATCH-FAULT-001",
                    "bind_id": 7001,
                    "process_type": "FORMATION",
                    "step_no": 1,
                    "step_name": "故障注入测试",
                    "step_status": "COMPLETED",
                    "sampling_interval_ms": 1000,
                    "points": [
                        {"elapsed_s": 0, "voltage_v": 3.2,
                         "current_a": 5.0, "temperature_c": 25.0},
                        {"elapsed_s": 1, "voltage_v": 3.21,
                         "current_a": 5.0, "temperature_c": 25.1},
                    ],
                },
            )
            self.assertEqual(status, 201)
            registration = created["data"]["reference_registration"]
            self.assertEqual(registration["status"], "queued")
            self.assertIn(registration["reason"],
                          ("register_failed", "vastbase_not_configured"))

            client = MongoClient(
                settings.MONGODB_URI,
                serverSelectionTimeoutMS=settings.MONGODB_SERVER_SELECTION_TIMEOUT_MS
            )
            try:
                db = client[FAULT_DB]
                self.assertEqual(
                    db["cell_step_curves"].count_documents({}), 1
                )
                pending = db["curve_ref_outbox"].count_documents(
                    {"status": "PENDING"}
                )
                failed = db["curve_ref_outbox"].count_documents(
                    {"status": "FAILED"}
                )
                self.assertEqual(pending, 1)
                self.assertEqual(failed, 0)
            finally:
                client.close()

            status, tasks = _get(base_url + "/api/curve-refs/pending")
            self.assertEqual(status, 200)
            self.assertEqual(tasks["data"]["pending_all"], 1)
            self.assertEqual(tasks["data"]["failed_all"], 0)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
            log.close()

            client = MongoClient(
                settings.MONGODB_URI,
                serverSelectionTimeoutMS=settings.MONGODB_SERVER_SELECTION_TIMEOUT_MS
            )
            try:
                test_base.assert_safe_database(FAULT_DB)
                client.drop_database(FAULT_DB)
            finally:
                client.close()


if __name__ == "__main__":
    unittest.main()
