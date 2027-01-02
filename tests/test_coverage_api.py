"""/api/coverage 切片概览：返回结构、默认值、空切片预警；组卷覆盖感知行为。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import edata
import eqbank
import epaper
import server


def _make_bank(questions):
    tmp = Path(tempfile.mkdtemp(prefix="eb_covapi_"))
    bank_dir = tmp / eqbank.BANK_DIR_NAME
    bank_dir.mkdir(parents=True, exist_ok=True)
    (bank_dir / "fixture.json").write_text(
        __import__("json").dumps(questions, ensure_ascii=False), encoding="utf-8")
    store = edata.Store(tmp / "data")
    # 以 tmp 为应用目录：不加载真实仓库的 data_bank / data_k12，夹具自包含
    bank = eqbank.QuestionBank(tmp, store)
    keep = {q["id"] for q in questions}
    bank._builtin = [q for q in bank._builtin if q["id"] in keep]
    bank._index = eqbank._build_index(bank._builtin)
    return bank


FAKE_QUESTIONS = [
    {"id": "m1", "stage": "小学", "grade": 1, "subject": "数学", "semester": "上",
     "chapter": "第一章 加与减", "type": "选择题", "knowledge": "加法",
     "difficulty": 1, "question": "1+1=？", "answer": "A"},
    {"id": "m2", "stage": "小学", "grade": 1, "subject": "数学", "semester": "下",
     "chapter": "第二章 比较", "type": "填空题", "knowledge": "比较",
     "difficulty": 2, "question": "3 比 2 大？", "answer": "是"},
    {"id": "m3", "stage": "小学", "grade": 2, "subject": "数学", "semester": "上",
     "chapter": "第三章 乘法", "type": "选择题", "knowledge": "乘法",
     "difficulty": 2, "question": "2×3=？", "answer": "B"},
    {"id": "x1", "stage": "考公考编", "subject": "行测", "type": "单选题",
     "knowledge": "言语理解", "difficulty": 2, "question": "行测题", "answer": "C"},
]


class CoverageSummaryTests(unittest.TestCase):
    def setUp(self):
        self.bank = _make_bank(FAKE_QUESTIONS)

    def test_structure_keys_present(self):
        r = self.bank.coverage_summary()
        for key in ("query", "questions", "chapters", "knowledge_points",
                    "questions_by_chapter", "warnings", "suggestions"):
            self.assertIn(key, r)
        self.assertEqual(r["questions"], 4)

    def test_default_query_empty_strings(self):
        r = self.bank.coverage_summary()
        self.assertEqual(r["query"], {"grade": "", "subject": "", "semester": "", "chapter": ""})

    def test_grade_subject_filter(self):
        r = self.bank.coverage_summary(grade="1", subject="数学")
        self.assertEqual(r["questions"], 2)
        self.assertEqual(r["chapters"], 2)
        self.assertEqual(r["knowledge_points"], 2)

    def test_subject_code_and_name_equivalent(self):
        by_name = self.bank.coverage_summary(subject="数学")
        by_code = self.bank.coverage_summary(subject="math")
        self.assertEqual(by_name["questions"], by_code["questions"])

    def test_semester_filter(self):
        fall = self.bank.coverage_summary(grade="1", subject="数学", semester="上")
        self.assertEqual(fall["questions"], 1)
        self.assertEqual(fall["questions_by_chapter"], {"第一章 加与减": 1})

    def test_empty_slice_warning(self):
        r = self.bank.coverage_summary(grade="9", subject="物理")
        self.assertEqual(r["questions"], 0)
        codes = [w["code"] for w in r["warnings"]]
        self.assertIn("empty_slice", codes)
        self.assertIn("subjects", r["suggestions"])
        self.assertIn("grades", r["suggestions"])

    def test_chapter_filter(self):
        r = self.bank.coverage_summary(chapter="第三章 乘法")
        self.assertEqual(r["questions"], 1)
        self.assertEqual(r["knowledge_points"], 1)


class AssembleCoverageAwareTests(unittest.TestCase):
    def _call(self, bank, body):
        captured = {}

        class Fake:
            def send_json(self, obj, status=200):
                captured.update(status=status, body=obj)

        with mock.patch.object(server, "BANK", bank):
            server.Handler.handle_paper_assemble(Fake(), body)
        return captured

    def _blueprint(self, count=5):
        return [{"section": "一、选择题", "type": "选择题", "count": count, "score": 3}]

    def test_default_behavior_unchanged_when_flag_off(self):
        bank = _make_bank(FAKE_QUESTIONS)
        out = self._call(bank, {"subject": "数学", "grade": "1",
                                "blueprint": self._blueprint(2)})
        body = out["body"]
        # 旧契约字段保持存在
        self.assertIn("count", body)
        self.assertIn("score", body)
        self.assertIn("missing", body)
        # 默认不开覆盖感知：warnings 为空，strict 为 false
        self.assertEqual(body["warnings"], [])
        self.assertFalse(body["coverage"]["strict"])
        self.assertEqual(body["coverage"]["pool_size"], 2)

    def test_coverage_aware_empty_slice_warns_and_no_fallback(self):
        bank = _make_bank(FAKE_QUESTIONS)
        out = self._call(bank, {
            "subject": "物理", "grade": "9", "coverage_aware": True,
            "blueprint": self._blueprint(10),
        })
        body = out["body"]
        codes = [w["code"] for w in body["warnings"]]
        self.assertIn("empty_slice", codes)
        self.assertEqual(body["count"], 0)
        self.assertTrue(body["coverage"]["strict"])
        self.assertTrue(body["suggest_widen"]["note"])

    def test_coverage_aware_keeps_scope_no_unrelated_questions(self):
        bank = _make_bank(FAKE_QUESTIONS)
        # 限定到「第二章 比较」，池内只有 1 道填空题；蓝图要 5 道选择
        out = self._call(bank, {
            "subject": "数学", "grade": "1", "chapter": "第二章 比较",
            "coverage_aware": True,
            "blueprint": self._blueprint(5),
        })
        body = out["body"]
        self.assertTrue(body["coverage"]["strict"])
        self.assertGreaterEqual(len(body["missing"]), 1)
        # 返回的题必须全部属于该章节，绝不静默补入其他章节题目
        for sec in body["paper"]["sections"]:
            for q in sec["questions"]:
                self.assertIn("第二章 比较", q.get("chapter", ""))
        codes = [w["code"] for w in body["warnings"]]
        self.assertIn("section_short", codes)

    def test_strict_assemble_does_not_fallback_to_whole_pool(self):
        # epaper 层：strict 模式下题型不匹配时不做整池兜底
        pool = [q for q in FAKE_QUESTIONS if q["id"] == "m2"]  # 填空题
        secs, missing = epaper.assemble_from_bank(
            self._blueprint(5), pool, strict=True)
        picked = sum(len(s["questions"]) for s in secs)
        self.assertEqual(picked, 0)
        self.assertEqual(missing[0]["need"], 5)


if __name__ == "__main__":
    unittest.main()
