"""知识点静态索引：条目规模、同名合并、题量合计、--check 一致性校验。"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "app"))

import build_knowledge_index as bki  # noqa: E402
import coverage_matrix as cm  # noqa: E402

INDEX_PATH = ROOT / "app" / "knowledge_index.json"
SCRIPT = ROOT / "scripts" / "build_knowledge_index.py"


def _load_index() -> dict:
    return json.loads(INDEX_PATH.read_text(encoding="utf-8"))


class KnowledgeIndexTests(unittest.TestCase):
    def setUp(self):
        self.index = _load_index()

    def test_schema_and_top_level(self):
        self.assertEqual(self.index["schema_version"], "1.0")
        self.assertIn("source_commit", self.index)
        self.assertIsInstance(self.index["counts_total"], int)
        self.assertIsInstance(self.index["items"], list)

    def test_item_count_at_least_4000(self):
        self.assertGreaterEqual(len(self.index["items"]), 4000)

    def test_knowledge_names_unique(self):
        names = [it["knowledge"] for it in self.index["items"]]
        self.assertEqual(len(names), len(set(names)))

    def test_counts_sum_equals_k12_questions(self):
        records, _, _ = cm.load_k12(cm.APP_DIR)
        known = [r for r in records if str(r.get("knowledge") or "").strip()]
        self.assertEqual(self.index["counts_total"], len(known))
        self.assertEqual(sum(it["count"] for it in self.index["items"]), len(known))

    def test_dimension_lists_deduped_and_sorted(self):
        for it in self.index["items"]:
            for field in ("stages", "subjects", "grades", "chapters"):
                vals = it[field]
                self.assertEqual(vals, sorted(vals))
                self.assertEqual(len(vals), len(set(vals)))

    def test_ordered_by_count_desc_then_name(self):
        items = self.index["items"]
        keys = [(-it["count"], it["knowledge"]) for it in items]
        self.assertEqual(keys, sorted(keys))

    def test_fresh_build_matches_committed_index(self):
        fresh = bki.build_index(cm.APP_DIR)
        problems = bki._diff(fresh, self.index)
        self.assertEqual(problems, [])


class KnowledgeIndexCheckCliTests(unittest.TestCase):
    """--check：与现有文件一致退出 0；篡改后非零退出。"""

    def _run_check(self) -> int:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--check"], cwd=ROOT,
            capture_output=True, text=True)
        return proc.returncode

    def test_check_passes_on_committed_index(self):
        self.assertEqual(self._run_check(), 0)

    def test_check_fails_after_tamper(self):
        backup = INDEX_PATH.read_text(encoding="utf-8")
        try:
            data = json.loads(backup)
            data["items"][0]["count"] += 999  # 篡改题量
            INDEX_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            self.assertNotEqual(self._run_check(), 0)
        finally:
            INDEX_PATH.write_text(backup, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
