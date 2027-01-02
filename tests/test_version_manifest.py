"""版本清单一致性：version_manifest.json 与源码 / Edge Function / 题库快照对齐。"""
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

MANIFEST = ROOT / "app" / "version_manifest.json"
SERVER_PY = ROOT / "app" / "server.py"
EDGE_TS = ROOT / "supabase" / "functions" / "examboost-data" / "index.ts"
CHECK_SCRIPT = ROOT / "scripts" / "check_versions.py"


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def test_required_fields_present(self):
        for key in ("source_version", "taxonomy_version", "api_contract_version",
                    "bank_commit", "data_snapshot", "key_files"):
            self.assertIn(key, self.manifest, f"缺少清单字段 {key}")

    def test_source_version_matches_server(self):
        m = re.search(r'^VERSION\s*=\s*"([^"]+)"', SERVER_PY.read_text(encoding="utf-8"), re.M)
        self.assertEqual(m.group(1), self.manifest["source_version"])

    def test_bank_commit_matches_edge_function(self):
        text = EDGE_TS.read_text(encoding="utf-8")
        m = re.search(r'const\s+BANK_COMMIT\s*=\s*"([0-9a-f]+)"', text)
        self.assertEqual(m.group(1), self.manifest["bank_commit"])

    def test_key_files_exist(self):
        for f in self.manifest["key_files"]:
            self.assertTrue((ROOT / f).exists(), f"关键文件缺失: {f}")

    def test_snapshot_counts_present(self):
        snap = self.manifest["data_snapshot"]
        for key in ("builtin_bank_questions", "k12_questions", "k12_topics",
                    "k12_dependencies", "total_questions", "data_sha256"):
            self.assertIn(key, snap)

    def test_check_script_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, str(CHECK_SCRIPT)], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(proc.returncode, 0, f"版本校验失败:\n{proc.stdout}\n{proc.stderr}")

    def test_check_script_json_mode(self):
        proc = subprocess.run(
            [sys.executable, str(CHECK_SCRIPT), "--json"], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(proc.returncode, 0)
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["problems"], [])


if __name__ == "__main__":
    unittest.main()
