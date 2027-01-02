"""知识点检索：关键词命中、真分页、别名归并、空结果建议；facets/v2 分页元数据。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import edata
import eqbank


def _make_bank(questions):
    tmp = Path(tempfile.mkdtemp(prefix="eb_kp_"))
    bank_dir = tmp / eqbank.BANK_DIR_NAME
    bank_dir.mkdir(parents=True, exist_ok=True)
    (bank_dir / "fixture.json").write_text(
        json.dumps(questions, ensure_ascii=False), encoding="utf-8")
    store = edata.Store(tmp / "data")
    bank = eqbank.QuestionBank(tmp, store)
    # 剥除模块内置种子题，保证断言只围绕本夹具的题目
    keep = {q["id"] for q in questions}
    bank._builtin = [q for q in bank._builtin if q["id"] in keep]
    bank._index = eqbank._build_index(bank._builtin)
    return bank


class KnowledgeSearchTests(unittest.TestCase):
    def setUp(self):
        self.bank = _make_bank([
            {"id": "k1", "stage": "考公考编", "subject": "行测", "type": "单选题",
             "difficulty": 1, "question": "容斥原理题", "knowledge": "容斥原理", "answer": "A"},
            {"id": "k2", "stage": "考公考编", "subject": "行测", "type": "单选题",
             "difficulty": 1, "question": "容斥问题题", "knowledge": "容斥问题", "answer": "B"},
            {"id": "k3", "stage": "考公考编", "subject": "行测", "type": "单选题",
             "difficulty": 2, "question": "图形推理一", "knowledge": "图形推理", "answer": "C"},
            {"id": "k4", "stage": "考研", "subject": "政治", "type": "单选题",
             "difficulty": 1, "question": "唯物论一", "knowledge": "唯物论", "answer": "D"},
            {"id": "k5", "stage": "考研", "subject": "政治", "type": "单选题",
             "difficulty": 2, "question": "唯物论二", "knowledge": "马原唯物论", "answer": "A"},
        ])

    def test_total_counts_distinct_canonical(self):
        r = self.bank.search_knowledge()
        # 容斥原理/容斥问题 归并为同一规范名；唯物论/马原唯物论 归并
        self.assertEqual(r["total"], 3)

    def test_pagination_page_and_has_more(self):
        r1 = self.bank.search_knowledge(limit=2, offset=0)
        self.assertEqual(len(r1["items"]), 2)
        self.assertTrue(r1["has_more"])
        self.assertEqual(r1["total"], 3)
        r2 = self.bank.search_knowledge(limit=2, offset=2)
        self.assertEqual(len(r2["items"]), 1)
        self.assertFalse(r2["has_more"])

    def test_offset_beyond_total_returns_empty(self):
        r = self.bank.search_knowledge(limit=5, offset=100)
        self.assertEqual(r["items"], [])
        self.assertEqual(r["total"], 3)
        self.assertFalse(r["has_more"])

    def test_keyword_hits_alias(self):
        r = self.bank.search_knowledge(q="容斥原理")
        self.assertEqual(r["total"], 1)
        self.assertEqual(r["items"][0]["knowledge"], "容斥问题")

    def test_keyword_subject_filter(self):
        r = self.bank.search_knowledge(subject="政治")
        self.assertEqual(r["total"], 1)  # 唯物论归并
        self.assertEqual(r["items"][0]["knowledge"], "唯物论")

    def test_empty_result_returns_suggestions(self):
        r = self.bank.search_knowledge(q="完全不存在的知识点")
        self.assertEqual(r["total"], 0)
        self.assertIn("stages", r["suggestions"])
        self.assertIn("subjects", r["suggestions"])
        self.assertTrue(r["suggestions"]["stages"])
        self.assertTrue(r["suggestions"]["alias_hint"])

    def test_empty_result_alias_hint_when_resolved(self):
        # 先清掉该知识点题目：选一个有别名但当前范围没有的学科
        r = self.bank.search_knowledge(q="光合作用", subject="政治")
        self.assertEqual(r["total"], 0)
        self.assertIn("光合作用", r["suggestions"]["alias_hint"])

    def test_facets_v2_exposes_pagination_metadata(self):
        f = self.bank.facets_v2()
        self.assertEqual(f["_knowledge_total"], 3)
        self.assertIn("knowledge_limit", f)
        self.assertIn("knowledge_offset", f)
        self.assertIn("knowledge_has_more", f)
        # 旧字段 knowledge 仍存在（当前页），保证既有调用方拿得到选项
        self.assertIsInstance(f["knowledge"], dict)

    def test_facets_v2_page_slice(self):
        f1 = self.bank.facets_v2(kp_limit=2, kp_offset=0)
        self.assertEqual(len(f1["knowledge"]), 2)
        f2 = self.bank.facets_v2(kp_limit=2, kp_offset=2)
        self.assertEqual(len(f2["knowledge"]), 1)

    def test_no_silent_240_truncation(self):
        # 构造超过 240 个知识点， facets 默认页不再静默截断成 240
        questions = []
        for i in range(250):
            questions.append({
                "id": f"x{i}", "stage": "通用", "subject": "科目",
                "type": "单选题", "difficulty": 1, "question": f"题 {i}",
                "knowledge": f"知识点{i}", "answer": "A",
            })
        bank = _make_bank(questions)
        f = bank.facets_v2()
        self.assertEqual(f["_knowledge_total"], 250)
        self.assertTrue(f["knowledge_has_more"])
        self.assertLess(len(f["knowledge"]), 250)


if __name__ == "__main__":
    unittest.main()
