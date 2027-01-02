"""manifest.coverage 与 coverage_matrix.json 一致性；篡改后校验必须失败。"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "app" / "version_manifest.json"
MATRIX = ROOT / "app" / "coverage_matrix.json"
CHECK = ROOT / "scripts" / "check_versions.py"
BUILD_CHECK = ROOT / "scripts" / "build_coverage.py"


class ManifestCoverageTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.matrix = json.loads(MATRIX.read_text(encoding="utf-8"))

    def test_coverage_block_present(self):
        cov = self.manifest.get("coverage")
        self.assertIsNotNone(cov)
        for key in ("cells_total", "cells_filled", "fill_rate",
                    "unpopulated_dimensions", "covered_questions"):
            self.assertIn(key, cov)

    def test_coverage_numbers_match_matrix(self):
        cov = self.manifest["coverage"]
        gs = self.matrix["grid"]["k12_stage_grade_subject"]
        self.assertEqual(cov["cells_total"], gs["cells_total"])
        self.assertEqual(cov["cells_filled"], gs["cells_filled"])
        self.assertEqual(cov["fill_rate"], gs["fill_rate"])
        self.assertEqual(cov["covered_questions"],
                         self.matrix["counts"]["total_questions"])
        self.assertEqual(cov["unpopulated_dimensions"],
                         [d["dimension"] for d in self.matrix["unpopulated_dimensions"]])

    def test_check_versions_exits_zero(self):
        proc = subprocess.run([sys.executable, str(CHECK)], capture_output=True,
                              text=True, cwd=ROOT)
        self.assertEqual(proc.returncode, 0, f"校验失败:\n{proc.stdout}\n{proc.stderr}")

    def test_build_coverage_check_exits_zero(self):
        proc = subprocess.run([sys.executable, str(BUILD_CHECK), "--check"],
                              capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(proc.returncode, 0, f"覆盖校验失败:\n{proc.stdout}\n{proc.stderr}")

    def test_tampered_coverage_block_fails_check(self):
        original = MANIFEST.read_text(encoding="utf-8")
        try:
            manifest = json.loads(original)
            manifest["coverage"]["fill_rate"] = 12.3
            MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                encoding="utf-8")
            proc = subprocess.run([sys.executable, str(CHECK)], capture_output=True,
                                 text=True, cwd=ROOT)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("coverage.fill_rate", proc.stdout)
        finally:
            MANIFEST.write_text(original, encoding="utf-8")

    def test_coverage_route_registered(self):
        server_src = (ROOT / "app" / "server.py").read_text(encoding="utf-8")
        self.assertIn('"/api/coverage"', server_src)


if __name__ == "__main__":
    unittest.main()
