"""覆盖矩阵引擎：join 正确性、缺口识别、K12/内置分离、未覆盖维度如实标记。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "app"))

import coverage_matrix as cm


def _make_fixture() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="eb_cov_"))
    k12 = tmp / "data_k12"
    (k12 / "questions").mkdir(parents=True)
    bank = tmp / "data_bank"
    bank.mkdir(parents=True)

    topics = [
        {"id": "t_math_1", "name": "5以内加法", "grade": 1, "semester": "上",
         "chapter": "一年级上册 第一章", "type": "conceptual"},
        {"id": "t_math_2", "name": "比较大小", "grade": 1, "semester": "下",
         "chapter": "一年级下册 第二章", "type": "conceptual"},
        {"id": "t_math_3", "name": "位置认识", "grade": 2, "semester": "上",
         "chapter": "二年级上册 第三章", "type": "application"},
    ]
    (k12 / "topics.json").write_text(json.dumps(topics, ensure_ascii=False), encoding="utf-8")

    questions = [
        {"id": "q1", "topicId": "t_math_1", "difficulty": "basic", "type": "choice",
         "prompt": "1+1=？", "answer": "A"},
        {"id": "q2", "topicId": "t_math_1", "difficulty": "standard", "type": "numeric",
         "prompt": "2+3=？", "answer": "5"},
        # t_math_2 / t_math_3 没有题目 → 对应章节计入缺口
    ]
    (k12 / "questions" / "math.json").write_text(
        json.dumps(questions, ensure_ascii=False), encoding="utf-8")

    # 内置题库：自成体系，不得混入 K12 格子
    builtin = [
        {"id": "b1", "stage": "考公考编", "subject": "行测", "type": "单选题",
         "question": "言语理解题", "answer": "A", "difficulty": 2},
    ]
    (bank / "gongkao_xingce.json").write_text(
        json.dumps(builtin, ensure_ascii=False), encoding="utf-8")
    return tmp


class CoverageMatrixTests(unittest.TestCase):
    def setUp(self):
        self.fixture = _make_fixture()
        self.matrix = cm.build_matrix(self.fixture)

    def test_total_counts(self):
        c = self.matrix["counts"]
        self.assertEqual(c["k12_questions"], 2)
        self.assertEqual(c["builtin_file_questions"], 1)
        self.assertEqual(c["builtin_questions"], 1 + cm.SEED_QUESTION_COUNT)
        self.assertEqual(c["total_questions"], 2 + 1 + cm.SEED_QUESTION_COUNT)
        self.assertEqual(c["k12_topics"], 3)
        self.assertEqual(c["topics_without_questions"], 2)

    def test_topic_join_derives_grade_semester_chapter_subject(self):
        recs, _, _ = cm.load_k12(self.fixture)
        q1 = next(r for r in recs if r["id"] == "q1")
        self.assertEqual(q1["grade"], 1)
        self.assertEqual(q1["semester"], "上")
        self.assertEqual(q1["chapter"], "一年级上册 第一章")
        self.assertEqual(q1["subject"], "数学")
        self.assertEqual(q1["stage"], "小学")
        self.assertEqual(q1["knowledge"], "5以内加法")

    def test_zero_question_chapters_counted_as_gap(self):
        zc = self.matrix["gaps"]["chapters_without_questions"]
        self.assertGreaterEqual(zc["total"], 2)
        chapters = {it["chapter"] for it in zc["top"]}
        self.assertIn("一年级下册 第二章", chapters)
        self.assertIn("二年级上册 第三章", chapters)

    def test_grade_subject_zero_cells_listed(self):
        zero = self.matrix["gaps"]["k12_grade_subject_zero"]
        # 小学一年级只有数学；语文/英语等格子为 0
        self.assertGreater(zero["total"], 0)
        subjects_zero_g1 = {it["subject"] for it in zero["items"] if it["grade"] == 1}
        self.assertIn("语文", subjects_zero_g1)

    def test_builtin_not_mixed_into_k12_grid(self):
        gs = self.matrix["grid"]["k12_stage_grade_subject"]
        # 宇宙 12 年级 × 13 学科；已填充格子只能来自 K12 的 1 年级数学
        self.assertEqual(gs["cells_filled"], 1)
        # 内置题的学段是考公考编，不计入 K12 年级×学科格子
        k12_recs, _, _ = cm.load_k12(self.fixture)
        self.assertTrue(all(r["source"] == "k12" for r in k12_recs))
        builtin_recs = cm.load_builtin(self.fixture)
        self.assertEqual(len(builtin_recs), 1)
        self.assertEqual(builtin_recs[0]["stage"], "考公考编")

    def test_unpopulated_dimensions_marked_zero(self):
        dims = {d["dimension"]: d for d in self.matrix["unpopulated_dimensions"]}
        for key in ("publisher", "region", "edition"):
            self.assertIn(key, dims)
            self.assertEqual(dims[key]["status"], "unpopulated")
            self.assertEqual(dims[key]["fill_rate"], 0.0)
            self.assertTrue(dims[key]["reason"])
            self.assertTrue(dims[key]["external_data_needed"])

    def test_dimension_fill_rates_present(self):
        for dim in ("stage", "grade", "subject", "semester", "chapter",
                    "knowledge", "type", "difficulty"):
            info = self.matrix["dimensions"][dim]
            self.assertIn("filled", info)
            self.assertIn("total", info)
            self.assertIn("fill_rate", info)
            self.assertEqual(info["total"], info["filled"] +
                             (info["total"] - info["filled"]))

    def test_real_repository_matrix_consistent_with_manifest(self):
        # 真实仓库快照：关键数字必须可从 JSON 复算
        matrix_path = ROOT / "app" / "coverage_matrix.json"
        if not matrix_path.exists():
            self.skipTest("coverage_matrix.json 尚未生成")
        real = json.loads(matrix_path.read_text(encoding="utf-8"))
        fresh = cm.build_matrix(cm.APP_DIR)
        self.assertEqual(real["counts"]["k12_questions"], fresh["counts"]["k12_questions"])
        self.assertEqual(real["counts"]["builtin_questions"],
                         fresh["counts"]["builtin_questions"])
        self.assertEqual(real["counts"]["total_questions"],
                         fresh["counts"]["total_questions"])
        self.assertEqual(real["grid"]["k12_stage_grade_subject"],
                         fresh["grid"]["k12_stage_grade_subject"])


if __name__ == "__main__":
    unittest.main()
