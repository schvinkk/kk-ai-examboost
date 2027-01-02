"""etaxonomy 分类与元数据规范：归一化、别名映射、章节映射、校验。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import etaxonomy


class NormalizeTests(unittest.TestCase):
    def test_stage_normalizes(self):
        self.assertEqual(etaxonomy.normalize_stage("初一"), "初中")
        self.assertEqual(etaxonomy.normalize_stage("考公"), "考公考编")
        self.assertEqual(etaxonomy.normalize_stage(""), "通用")

    def test_grade_normalizes(self):
        self.assertEqual(etaxonomy.normalize_grade("初一"), 7)
        self.assertEqual(etaxonomy.normalize_grade("11"), 11)
        self.assertEqual(etaxonomy.normalize_grade("13-16"), 13)
        self.assertEqual(etaxonomy.normalize_grade(None), 0)

    def test_subject_normalizes(self):
        self.assertEqual(etaxonomy.normalize_subject("高等数学"), "数学")
        self.assertEqual(etaxonomy.normalize_subject("行测"), "行测")
        self.assertEqual(etaxonomy.normalize_subject(""), "通用")

    def test_publisher_normalizes(self):
        self.assertEqual(etaxonomy.normalize_publisher("人教版"), "人教版")
        self.assertEqual(etaxonomy.normalize_publisher("北师大"), "北师大版")
        self.assertEqual(etaxonomy.normalize_publisher(""), "")

    def test_semester_normalizes(self):
        self.assertEqual(etaxonomy.normalize_semester("上册"), "上")
        self.assertEqual(etaxonomy.normalize_semester("第二学期"), "下")
        self.assertEqual(etaxonomy.normalize_semester(""), "")

    def test_type_normalizes(self):
        self.assertEqual(etaxonomy.normalize_type("单选"), "单选题")
        self.assertEqual(etaxonomy.normalize_type("判断"), "判断题")
        self.assertEqual(etaxonomy.normalize_type(""), "解答题")

    def test_difficulty_normalizes(self):
        self.assertEqual(etaxonomy.normalize_difficulty("难"), 3)
        self.assertEqual(etaxonomy.normalize_difficulty("基础"), 1)
        self.assertEqual(etaxonomy.normalize_difficulty(5), 3)
        self.assertEqual(etaxonomy.normalize_difficulty("x"), 1)

    def test_grade_label(self):
        self.assertEqual(etaxonomy.grade_label(7), "七年级")
        self.assertEqual(etaxonomy.grade_label(10), "高一")
        self.assertEqual(etaxonomy.grade_label(0), "不限")


class AliasTests(unittest.TestCase):
    def test_resolve_builtin_alias(self):
        res = etaxonomy.resolve_knowledge("容斥原理")
        self.assertTrue(res["found"])
        self.assertEqual(res["canonical"], "容斥问题")

    def test_resolve_unknown_keeps_raw(self):
        res = etaxonomy.resolve_knowledge("不存在的知识点xyz")
        self.assertFalse(res["found"])
        self.assertEqual(res["canonical"], "不存在的知识点xyz")

    def test_synonyms_contain_canonical(self):
        syn = etaxonomy.knowledge_synonyms("容斥原理")
        self.assertIn("容斥问题", syn)

    def test_register_aliases_extends(self):
        etaxonomy.register_aliases({"一元一次方程": ["linear eq"]})
        res = etaxonomy.resolve_knowledge("linear eq")
        self.assertTrue(res["found"])
        self.assertEqual(res["canonical"], "一元一次方程")

    def test_load_aliases_json_missing_is_safe(self):
        n = etaxonomy.load_aliases_json(Path("/nonexistent/aliases.json"))
        self.assertEqual(n, 0)


class ChapterTests(unittest.TestCase):
    def test_map_chapter_builds_path(self):
        m = etaxonomy.map_chapter("人教版", "2024", "上", "第三单元 测量")
        self.assertEqual(m["publisher"], "人教版")
        self.assertEqual(m["semester"], "上")
        self.assertIn("第三单元 测量", m["path"])

    def test_map_chapter_empty_levels(self):
        m = etaxonomy.map_chapter("", "", "", " only chapter ")
        self.assertEqual(m["publisher"], "")
        self.assertEqual(m["chapter"], "only chapter")


class RecordTests(unittest.TestCase):
    def test_build_record_standardizes(self):
        rec = etaxonomy.build_record({
            "id": "t1", "stage": "高一", "subject": "数学", "type": "单选",
            "difficulty": "难", "question": "1+1=?", "answer": "2",
            "knowledge": "容斥原理",
        })
        self.assertEqual(rec["stage"], "高中")
        self.assertEqual(rec["subject"], "数学")
        self.assertEqual(rec["type"], "单选题")
        self.assertEqual(rec["difficulty"], 3)
        self.assertEqual(rec["knowledge"], "容斥问题")
        self.assertEqual(rec["review_state"], "待审核")

    def test_ai_record_forced_to_ai_source_kind(self):
        rec = etaxonomy.build_record({"question": "q", "source": "官方真题"}, is_ai=True)
        self.assertEqual(rec["source_kind"], "AI原创模拟题")

    def test_validate_missing_required(self):
        issues = etaxonomy.validate_record({"question": ""})
        self.assertTrue(any("缺少必填" in i for i in issues))

    def test_validate_ai_cannot_call_itself_real(self):
        rec = etaxonomy.build_record({"question": "q", "source": "官方真题"}, is_ai=True)
        issues = etaxonomy.validate_record(rec)
        self.assertTrue(any("真题" in i for i in issues))

    def test_spec_is_complete(self):
        self.assertIn("source_kind", etaxonomy.TAXONOMY_SPEC)
        self.assertIn("review_state", etaxonomy.TAXONOMY_SPEC)


if __name__ == "__main__":
    unittest.main()
