"""曲线模拟/解析/校验的纯函数测试（不访问 MongoDB）。"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[2]
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from scripts import curve_data, import_curves  # noqa: E402
from tests.fixtures import (  # noqa: E402
    MODEL_ID,
    formation_template,
    grading_template,
    sample_identities
)


class CurveDataUnitTest(unittest.TestCase):
    # ------------------------------------------------------------------
    # 身份文件
    # ------------------------------------------------------------------
    def test_load_identities_jsonl_csv_and_dedupe(self):
        rows = sample_identities()[:2]
        duplicate = dict(rows[0])

        with tempfile.TemporaryDirectory() as tmp:
            jsonl_path = os.path.join(tmp, "identities.jsonl")
            with io.open(jsonl_path, "w", encoding="utf-8") as handle:
                for row in rows + [duplicate]:
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")

            loaded = curve_data.load_identities(jsonl_path)
            self.assertEqual(loaded["report"]["rows"], 3)
            self.assertEqual(loaded["report"]["loaded"], 2)
            self.assertEqual(loaded["report"]["duplicates"], 1)

            csv_path = os.path.join(tmp, "identities.csv")
            with io.open(csv_path, "w", encoding="utf-8", newline="") as handle:
                handle.write(
                    "cell_code,batch_no,bind_id,process_type,model_id\n"
                )
                handle.write(
                    "FC-CSV-000001,BATCH-CSV-001,9101,FORMATION,%s\n"
                    % MODEL_ID
                )
            loaded_csv = curve_data.load_identities(csv_path)
            self.assertEqual(loaded_csv["report"]["loaded"], 1)
            self.assertEqual(loaded_csv["identities"][0]["bind_id"], 9101)

    def test_identity_validation_errors(self):
        with self.assertRaises(curve_data.CurveDataError):
            curve_data.normalize_identity(
                {"cell_code": "C1", "batch_no": "B1",
                 "process_type": "FORMATION"},
                index=1, default_model_id=MODEL_ID
            )

        with self.assertRaises(curve_data.CurveDataError):
            curve_data.normalize_identity(
                {"cell_code": "C1", "batch_no": "B1", "bind_id": 1,
                 "process_type": "FORMING"},
                index=1, default_model_id=MODEL_ID
            )

        with self.assertRaises(curve_data.CurveDataError):
            curve_data.normalize_identity(
                {"cell_code": "C1", "batch_no": "B1", "bind_id": 0,
                 "process_type": "FORMATION"},
                index=1, default_model_id=MODEL_ID
            )

    def test_identity_same_key_different_batch_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "conflict.json")
            rows = sample_identities()[:1]
            conflict = dict(rows[0])
            conflict["batch_no"] = "BATCH-OTHER"
            with io.open(path, "w", encoding="utf-8") as handle:
                json.dump(rows + [conflict], handle, ensure_ascii=False)

            with self.assertRaises(curve_data.CurveDataError):
                curve_data.load_identities(path)

    # ------------------------------------------------------------------
    # 生成
    # ------------------------------------------------------------------
    def test_generated_documents_follow_template(self):
        for template, expected_steps in (
            (formation_template(3), 10),
            (grading_template(3), 8)
        ):
            documents = curve_data.build_curve_documents(
                sample_identities()[0], template
            )
            self.assertEqual(len(documents), expected_steps)

            for document, step in zip(documents, template["steps"]):
                points = document["points"]
                self.assertGreaterEqual(len(points), 2)
                self.assertEqual(points[0]["elapsed_s"], 0.0)
                self.assertEqual(
                    document["sampling_interval_ms"],
                    step["sampling_interval_ms"]
                )

                elapsed = [point["elapsed_s"] for point in points]
                self.assertEqual(elapsed, sorted(elapsed))
                duration = elapsed[-1] - elapsed[0]
                self.assertLessEqual(
                    abs(duration - step["duration_s"]),
                    step["sampling_interval_ms"] / 1000.0 + 0.01
                )

                for point in points:
                    self.assertGreaterEqual(
                        point["voltage_v"], step["voltage_min_v"]
                    )
                    self.assertLessEqual(
                        point["voltage_v"], step["voltage_max_v"]
                    )
                    self.assertGreaterEqual(
                        point["temperature_c"], step["temperature_min_c"]
                    )
                    self.assertLessEqual(
                        point["temperature_c"], step["temperature_max_c"]
                    )

                if step["mode"] == "REST":
                    self.assertTrue(all(p["current_a"] == 0 for p in points))
                elif step["mode"] == "CC_CHARGE":
                    self.assertTrue(all(p["current_a"] > 0 for p in points))
                elif step["mode"] == "CC_DISCHARGE":
                    self.assertTrue(all(p["current_a"] < 0 for p in points))

    def test_generation_is_deterministic(self):
        template = formation_template(3)
        identity = sample_identities()[0]

        first = curve_data.build_curve_documents(identity, template, 7)
        second = curve_data.build_curve_documents(identity, template, 7)
        third = curve_data.build_curve_documents(identity, template, 8)

        self.assertEqual(first, second)
        self.assertNotEqual(first, third)

    def test_point_count_is_capped(self):
        count = curve_data.estimate_point_count(
            duration_s=1_000_000, interval_ms=10
        )
        self.assertLessEqual(count, curve_data.MAX_GENERATED_POINTS)
        self.assertGreaterEqual(count, 2)

    def test_step_duration_fallback(self):
        step = {
            "mode": "CC_CHARGE",
            "current_a": 28.0,
            "duration_s": None
        }
        duration = curve_data.step_duration(step)
        self.assertGreater(duration, 0)
        self.assertLessEqual(duration, 7200)

    # ------------------------------------------------------------------
    # 校验 / 文件解析
    # ------------------------------------------------------------------
    def test_validate_generated_document(self):
        document = curve_data.build_curve_documents(
            sample_identities()[0], formation_template(3)
        )[0]

        stored = dict(document)
        stored["point_count"] = len(document["points"])
        stored["duration_s"] = (
            document["points"][-1]["elapsed_s"]
            - document["points"][0]["elapsed_s"]
        )
        stored["created_at"] = "2026-11-11T00:00:00Z"
        stored["is_archived"] = False

        self.assertEqual(curve_data.validate_document(stored), [])

        corrupted = dict(stored)
        corrupted["point_count"] = len(document["points"]) + 1
        problems = curve_data.validate_document(corrupted)
        self.assertTrue(any("point_count" in item for item in problems))

    def test_import_cli_dry_run_and_invalid(self):
        document = curve_data.build_curve_documents(
            sample_identities()[0], formation_template(3)
        )[0]
        invalid = dict(document)
        invalid["step_no"] = 0

        with tempfile.TemporaryDirectory() as tmp:
            good_path = os.path.join(tmp, "good.jsonl")
            with io.open(good_path, "w", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(document, ensure_ascii=False) + "\n"
                )

            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = import_curves.main([
                    "--input", good_path, "--json"
                ])
            output = json.loads(buffer.getvalue())
            self.assertEqual(code, 0)
            self.assertFalse(output["applied"])
            self.assertEqual(output["valid_documents"], 1)

            bad_path = os.path.join(tmp, "bad.jsonl")
            with io.open(bad_path, "w", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(invalid, ensure_ascii=False) + "\n"
                )

            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = import_curves.main([
                    "--input", bad_path, "--json"
                ])
            self.assertEqual(code, 1)

    def test_load_curve_file_valid_and_invalid(self):
        document = curve_data.build_curve_documents(
            sample_identities()[0], formation_template(3)
        )[0]
        invalid = dict(document)
        invalid["process_type"] = "FORMING"

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "curves.json")
            with io.open(path, "w", encoding="utf-8") as handle:
                json.dump([document, invalid], handle, ensure_ascii=False)

            loaded = curve_data.load_curve_file(path)
            self.assertEqual(len(loaded["documents"]), 1)
            self.assertEqual(len(loaded["errors"]), 1)
            self.assertIn("process_type", loaded["errors"][0]["error"])


if __name__ == "__main__":
    unittest.main()
