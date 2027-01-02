#!/usr/bin/env python3
"""题库覆盖矩阵引擎（Phase 2：数据厚度可被外部检验）。

扫描范围（只读，不改动既有数据）：
- ``app/data_k12/questions/*.json``：K12 题目，通过 ``topicId`` 与
  ``app/data_k12/topics.json`` join 得到年级 / 上下册 / 章节 / 知识点；
  学科由题目文件名（学科代码）映射。
- ``app/data_bank/*.json``：内置题库（考公 / 考研 / 诗词等），字段自成体系，
  与 K12 格子分开统计，绝不混入 K12 的年级 × 学科格子。

输出：
- ``app/coverage_matrix.json``：机读矩阵（schema_version / generated_at /
  source_commit / dimensions / grid / gaps / unpopulated_dimensions / counts）；
- ``docs/COVERAGE_MATRIX.md``：人读报告，表格数字全部由本脚本生成。

口径详见 ``docs/TAXONOMY.md`` 的「覆盖矩阵口径」一节。纯标准库，离线可跑。

用法：
    python3 scripts/coverage_matrix.py            # 生成两份产物
    python3 scripts/coverage_matrix.py --check   # 仅校验已有 JSON 与现数据一致
"""
import collections
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"

# K12 学科代码 → 规范名（与 ek12.SUBJECTS 保持一致；这里独立列一份，避免引擎
# 依赖运行期题库对象，方便测试与离线复算）。
K12_SUBJECTS = [
    ("math", "数学"), ("chinese", "语文"), ("english", "英语"),
    ("physics", "物理"), ("chemistry", "化学"), ("biology", "生物"),
    ("history", "历史"), ("geography", "地理"), ("morality", "道德与法治"),
    ("politics", "思想政治"), ("science", "科学"), ("coding", "编程"),
    ("ai_literacy", "人工智能素养"),
]
SUBJECT_NAME = dict(K12_SUBJECTS)

# 课程课标口径的年级宇宙：小学 1-6、初中 7-9、高中 10-12。
GRADE_UNIVERSE = list(range(1, 13))
SEMESTER_UNIVERSE = ["上", "下"]

K12_Q_DIR = "data_k12/questions"
K12_TOPICS = "data_k12/topics.json"
BANK_DIR = "data_bank"

# eqbank.SEED_QUESTIONS：data_bank 缺失时的内置兜底种子题（与 eqbank 保持一致）。
SEED_QUESTION_COUNT = 3

DIFF_MAP = {"basic": 1, "standard": 2, "challenge": 3, "advanced": 3}
TYPE_MAP = {"choice": "选择题", "numeric": "填空题", "short": "解答题",
            "multi": "多选题", "judge": "判断题", "self": "解答题"}


def stage_of_grade(grade):
    """年级编号 → 学段（与 ek12.STAGE_OF_GRADE 同口径）。"""
    try:
        g = int(grade or 0)
    except (TypeError, ValueError):
        return ""
    if g <= 0:
        return ""
    if g <= 6:
        return "小学"
    if g <= 9:
        return "初中"
    return "高中"


def _read_json(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None
    return data


def load_k12(app_dir: Path):
    """返回 (records, topics_index, chapters_meta, unmatched)。"""
    topics_path = app_dir / K12_TOPICS
    topics_raw = _read_json(topics_path) or []
    topics = {t["id"]: t for t in topics_raw if isinstance(t, dict) and t.get("id")}

    records = []
    unmatched = []
    q_dir = app_dir / K12_Q_DIR
    for f in sorted(q_dir.glob("*.json")):
        if f.stem == "index":  # index.json 是清单，不是题目
            continue
        data = _read_json(f)
        if not isinstance(data, list):
            continue
        subject_code = f.stem
        for q in data:
            if not isinstance(q, dict):
                continue
            tid = q.get("topicId", "")
            topic = topics.get(tid)
            if topic is None:
                unmatched.append(q.get("id") or f"{subject_code}_{len(records)}")
                grade = semester = chapter = knowledge = ""
            else:
                grade = topic.get("grade") or 0
                semester = str(topic.get("semester") or "").strip()
                chapter = str(topic.get("chapter") or "").strip()
                knowledge = str(topic.get("name") or "").strip()
            try:
                diff = DIFF_MAP.get(q.get("difficulty"), 2)
            except (TypeError, ValueError):
                diff = 2
            records.append({
                "source": "k12",
                "id": str(q.get("id") or ""),
                "stage": stage_of_grade(grade),
                "grade": grade or 0,
                "subject": SUBJECT_NAME.get(subject_code, subject_code),
                "subject_code": subject_code,
                "semester": semester,
                "chapter": chapter,
                "knowledge": knowledge,
                "type": TYPE_MAP.get(q.get("type"), str(q.get("type") or "选择题")),
                "difficulty": diff,
                "topicId": tid,
            })
    return records, topics, unmatched


def load_builtin(app_dir: Path):
    """内置题库：字段自成体系（stage/subject/...），单独统计。"""
    records = []
    bank_dir = app_dir / BANK_DIR
    for f in sorted(bank_dir.glob("*.json")):
        data = _read_json(f)
        if not isinstance(data, list):
            continue
        for q in data:
            if not isinstance(q, dict):
                continue
            text = str(q.get("question") or "").strip()
            if not text:
                continue
            try:
                diff = int(q.get("difficulty") or 1)
            except (TypeError, ValueError):
                diff = 1
            records.append({
                "source": "builtin",
                "id": str(q.get("id") or ""),
                "stage": str(q.get("stage") or "").strip(),
                "grade": q.get("grade") or 0,
                "subject": str(q.get("subject") or "").strip(),
                "semester": str(q.get("semester") or q.get("term") or "").strip(),
                "chapter": str(q.get("chapter") or "").strip(),
                "knowledge": str(q.get("knowledge") or "").strip(),
                "type": str(q.get("type") or "").strip(),
                "difficulty": diff,
            })
    return records


def _is_filled(value):
    if value is None:
        return False
    if isinstance(value, (list, dict)):
        return len(value) > 0
    if isinstance(value, int):
        return value != 0
    return str(value).strip() != ""


def _dim_fill(records, field):
    total = len(records)
    by_value = collections.Counter()
    filled = 0
    for r in records:
        v = r.get(field)
        if _is_filled(v):
            filled += 1
            by_value[str(v)] += 1
    by_source = collections.defaultdict(lambda: {"filled": 0, "total": 0})
    for r in records:
        bucket = by_source[r["source"]]
        bucket["total"] += 1
        if _is_filled(r.get(field)):
            bucket["filled"] += 1
    for bucket in by_source.values():
        bucket["fill_rate"] = round(100 * bucket["filled"] / bucket["total"], 1) if bucket["total"] else 0.0
    return {
        "total": total,
        "filled": filled,
        "fill_rate": round(100 * filled / total, 1) if total else 0.0,
        "by_value": dict(sorted(by_value.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_source": dict(by_source),
    }


def _cells(records, key_fn):
    filled_keys = {key_fn(r) for r in records if all(_is_filled(x) for x in key_fn(r))}
    return filled_keys


def build_matrix(app_dir: Path = APP_DIR):
    k12_records, topics, unmatched = load_k12(app_dir)
    builtin_records = load_builtin(app_dir)
    records = k12_records + builtin_records

    # ---------- 维度填充率 ----------
    dims = ["stage", "grade", "subject", "semester", "chapter", "knowledge", "type", "difficulty"]
    dimensions = {d: _dim_fill(records, d) for d in dims}

    # ---------- K12 交叉格子 ----------
    k12 = [r for r in k12_records]
    k12_by_gs = collections.Counter((r["grade"], r["subject_code"]) for r in k12)
    k12_by_gss = collections.Counter((r["grade"], r["subject_code"], r["semester"]) for r in k12)

    gs_total = len(GRADE_UNIVERSE) * len(K12_SUBJECTS)
    gs_filled = sum(1 for g in GRADE_UNIVERSE for code, _ in K12_SUBJECTS if k12_by_gs[(g, code)] > 0)

    gss_total = len(GRADE_UNIVERSE) * len(K12_SUBJECTS) * len(SEMESTER_UNIVERSE)
    gss_filled = sum(1 for g in GRADE_UNIVERSE for code, _ in K12_SUBJECTS
                     for sem in SEMESTER_UNIVERSE if k12_by_gss[(g, code, sem)] > 0)

    # 章节格子：宇宙 = topics.json 出现过的全部章节；有 ≥1 题即计为已填充。
    chapters_in_topics = sorted({str(t.get("chapter") or "").strip() for t in topics.values()
                                 if str(t.get("chapter") or "").strip()})
    chapters_with_q = {r["chapter"] for r in k12 if r["chapter"]}
    chapter_filled = [c for c in chapters_in_topics if c in chapters_with_q]

    grid = {
        "k12_stage_grade_subject": {
            "definition": "学段 × 年级(1-12) × K12 学科；格子内有 ≥1 题计为已填充。",
            "cells_total": gs_total,
            "cells_filled": gs_filled,
            "fill_rate": round(100 * gs_filled / gs_total, 1) if gs_total else 0.0,
        },
        "k12_stage_grade_subject_semester": {
            "definition": "学段 × 年级(1-12) × K12 学科 × 上下册（上/下）；有 ≥1 题计为已填充。",
            "cells_total": gss_total,
            "cells_filled": gss_filled,
            "fill_rate": round(100 * gss_filled / gss_total, 1) if gss_total else 0.0,
        },
        "k12_chapter": {
            "definition": "章节来自 topics.json 的 chapter 字段；该章节下有 ≥1 题即计为已填充。",
            "cells_total": len(chapters_in_topics),
            "cells_filled": len(chapter_filled),
            "fill_rate": round(100 * len(chapter_filled) / len(chapters_in_topics), 1)
            if chapters_in_topics else 0.0,
        },
    }

    # ---------- 缺口：年级 × 学科 0 题格子 ----------
    zero_gs = []
    for g in GRADE_UNIVERSE:
        for code, name in K12_SUBJECTS:
            if k12_by_gs[(g, code)] == 0:                zero_gs.append({
                    "grade": g, "stage": stage_of_grade(g),
                    "subject_code": code, "subject": name, "questions": 0,
                })

    # ---------- 缺口：无题目章节 ----------
    id_prefix = {
        "cnm": "math", "cnc": "chinese", "cne": "english", "cnp": "physics",
        "cnk": "chemistry", "cnb": "biology", "cnh": "history", "cng": "geography",
        "cnd": "morality", "cnz": "politics", "cns": "science", "cnpr": "coding",
        "cna": "ai_literacy",
    }

    def _subject_of(tid):
        for pref, code in id_prefix.items():
            if tid.startswith(pref):
                return SUBJECT_NAME.get(code, code)
        return ""

    topics_by_chapter = collections.defaultdict(list)
    for tid, t in topics.items():
        ch = str(t.get("chapter") or "").strip()
        if ch:
            topics_by_chapter[ch].append(tid)
    chapter_q_count = collections.Counter(r["chapter"] for r in k12 if r["chapter"])
    zero_chapters = []
    for ch, tids in topics_by_chapter.items():
        if chapter_q_count[ch] == 0:
            sample_topic = next(topics[tid] for tid in tids)
            zero_chapters.append({
                "chapter": ch,
                "grade": sample_topic.get("grade") or 0,
                "stage": stage_of_grade(sample_topic.get("grade")),
                "subject": _subject_of(sample_topic["id"]),
                "topics": len(tids),
            })
    zero_chapters.sort(key=lambda x: (x["grade"], x["subject"], x["chapter"]))

    topics_with_q = {r["topicId"] for r in k12 if r["topicId"]}
    gaps = {
        "k12_grade_subject_zero": {
            "definition": "K12 年级(1-12) × 学科宇宙中题量为 0 的格子。",
            "total": len(zero_gs),
            "cells_total": gs_total,
            "items": zero_gs,
        },
        "chapters_without_questions": {
            "definition": "topics.json 中存在、但没有任何题目的章节（按章节聚合）。",
            "total": len(zero_chapters),
            "top": zero_chapters[:100],
        },
        "topics_without_questions": {
            "total": len([t for t in topics if t not in topics_with_q]),
        },
    }

    # ---------- 数据中不存在的维度（如实标未覆盖，不臆造填充率） ----------
    unpopulated_dimensions = [
        {
            "dimension": "publisher",
            "label": "教材出版社",
            "status": "unpopulated",
            "fill_rate": 0.0,
            "reason": "现有题目与 topics.json 均不携带出版社字段（人教 / 北师大 / 苏教 / 外研等）。",
            "external_data_needed": "需要授权或公开的课标教材目录，按出版社 × 年级 × 学科 × 章节建立映射，再回写到题目或知识点记录上。",
        },
        {
            "dimension": "region",
            "label": "地区",
            "status": "unpopulated",
            "fill_rate": 0.0,
            "reason": "现有题目不携带省 / 市 / 考试地区标注，无法区分地方卷与全国通用内容。",
            "external_data_needed": "需要地方考试大纲、省市历年真题及其地区标注，或授权的地方题库元数据。",
        },
        {
            "dimension": "edition",
            "label": "教材修订批次 / 版本年份",
            "status": "unpopulated",
            "fill_rate": 0.0,
            "reason": "现有题目与知识点不携带教材版本年份、修订批次（如 2024 版、修订批次号）。",
            "external_data_needed": "需要教材版本目录与修订批次对照数据，以及题点与具体版本章节的对应关系。",
        },
    ]

    counts = {
        "k12_questions": len(k12_records),
        "builtin_file_questions": len(builtin_records),
        "builtin_seed_questions": SEED_QUESTION_COUNT,
        "builtin_questions": len(builtin_records) + SEED_QUESTION_COUNT,
        "total_questions": len(records) + SEED_QUESTION_COUNT,
        "k12_topics": len(topics),
        "topics_with_questions": len(topics_with_q),
        "topics_without_questions": gaps["topics_without_questions"]["total"],
        "k12_unmatched_questions": len(unmatched),
        "chapters_total": len(chapters_in_topics),
        "chapters_filled": len(chapter_filled),
    }

    return {
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_commit": _current_git_commit(),
        "scope": {
            "k12_dir": "app/data_k12",
            "builtin_dir": "app/data_bank",
            "note": "K12 题目经 topicId join topics.json 推导年级/上下册/章节/知识点；内置题库单独统计，不混入 K12 格子。",
        },
        "dimensions": dimensions,
        "grid": grid,
        "gaps": gaps,
        "unpopulated_dimensions": unpopulated_dimensions,
        "counts": counts,
    }


def _current_git_commit():
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                             text=True, check=True, timeout=5)
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _pct(n, d):
    return round(100 * n / d, 1) if d else 0.0


def render_markdown(m: dict) -> str:
    c = m["counts"]
    lines = []
    lines.append("# 题库覆盖矩阵（COVERAGE MATRIX）")
    lines.append("")
    lines.append("> 本报告数字由 `scripts/coverage_matrix.py` 自动生成，请勿手写修改；")
    lines.append("> 复算口径见 `docs/TAXONOMY.md` 的「覆盖矩阵口径」一节。")
    lines.append("")
    lines.append(f"- 生成时间（UTC）：{m['generated_at']}")
    lines.append(f"- 源码提交：`{m.get('source_commit') or '不可用（非 git 环境）'}`")
    lines.append("")
    lines.append("## 一、总量概览")
    lines.append("")
    lines.append("| 指标 | 数量 |")
    lines.append("| --- | ---: |")
    lines.append(f"| 题目总数（K12 + 内置） | {c['total_questions']} |")
    lines.append(f"| K12 题目 | {c['k12_questions']} |")
    lines.append(f"| 内置题库题目 | {c['builtin_questions']} |")
    lines.append(f"| K12 知识点节点（topics.json） | {c['k12_topics']} |")
    lines.append(f"| 有题目的知识点节点 | {c['topics_with_questions']} |")
    lines.append(f"| 无题目的知识点节点 | {c['topics_without_questions']} |")
    lines.append(f"| K12 未匹配到 topic 的题目 | {c['k12_unmatched_questions']} |")
    lines.append("")

    lines.append("## 二、维度填充率")
    lines.append("")
    lines.append("填充率 = 该维度有值题数 / 总题数。空值（空串 / 0 / 空列表）计为未填充。")
    lines.append("维度分母按 `data_bank` 实际文件题目计算；另含 3 道内置兜底种子题（计入总量概览）。")
    lines.append("")
    lines.append("| 维度 | 有值题数 | 总题数 | 填充率 |")
    lines.append("| --- | ---: | ---: | ---: |")
    dim_label = {
        "stage": "学段", "grade": "年级", "subject": "学科", "semester": "上下册",
        "chapter": "章节", "knowledge": "知识点", "type": "题型", "difficulty": "难度",
    }
    for d, info in m["dimensions"].items():
        lines.append(f"| {dim_label.get(d, d)} | {info['filled']} | {info['total']} | {info['fill_rate']}% |")
    lines.append("")

    lines.append("## 三、交叉格子填充率（K12）")
    lines.append("")
    lines.append("| 格子口径 | 格子总数 | 已填充格子 | 填充率 |")
    lines.append("| --- | ---: | ---: | ---: |")
    for key, g in m["grid"].items():
        lines.append(f"| {g['definition']} | {g['cells_total']} | {g['cells_filled']} | {g['fill_rate']}% |")
    lines.append("")

    zero = m["gaps"]["k12_grade_subject_zero"]
    lines.append("## 四、缺口：0 题的年级 × 学科格子")
    lines.append("")
    lines.append(f"宇宙共 {zero['cells_total']} 格，其中题量为 0 的有 **{zero['total']}** 格。")
    lines.append("")
    if zero["items"]:
        lines.append("| 学段 | 年级 | 学科 |")
        lines.append("| --- | ---: | --- |")
        for it in zero["items"]:
            lines.append(f"| {it['stage']} | {it['grade']} | {it['subject']} |")
    else:
        lines.append("当前快照下无 0 题格子。")
    lines.append("")

    zc = m["gaps"]["chapters_without_questions"]
    lines.append("## 五、缺口：无题目章节")
    lines.append("")
    lines.append(f"topics.json 共 {c['chapters_total']} 个章节，其中 **{zc['total']}** 个章节没有任何题目。")
    lines.append("")
    if zc["top"]:
        lines.append("| 学段 | 年级 | 章节 | 知识点数 |")
        lines.append("| --- | ---: | --- | ---: |")
        for it in zc["top"][:50]:
            lines.append(f"| {it['stage']} | {it['grade']} | {it['chapter']} | {it['topics']} |")
    else:
        lines.append("当前快照下所有章节均至少有 1 题；该清单随数据更新持续复算。")
    lines.append("")

    lines.append("## 六、数据中暂未覆盖的维度")
    lines.append("")
    lines.append("以下维度在现有数据中**完全不存在**，填充率如实记为 0%，未做任何估算或编造。")
    lines.append("")
    for d in m["unpopulated_dimensions"]:
        lines.append(f"### {d['label']}（`{d['dimension']}`）")
        lines.append("")
        lines.append(f"- 状态：{d['status']}；填充率：{d['fill_rate']}%")
        lines.append(f"- 原因：{d['reason']}")
        lines.append(f"- 补齐所需外部数据：{d['external_data_needed']}")
        lines.append("")
    return "\n".join(lines)


def write_outputs(matrix: dict, app_dir: Path = APP_DIR, root: Path = ROOT):
    json_path = root / "app" / "coverage_matrix.json"
    md_path = root / "docs" / "COVERAGE_MATRIX.md"
    json_path.write_text(json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(render_markdown(matrix), encoding="utf-8")
    return json_path, md_path


def _load_existing(root: Path):
    p = root / "app" / "coverage_matrix.json"
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def main():
    check_only = "--check" in sys.argv
    matrix = build_matrix(APP_DIR)
    if check_only:
        existing = _load_existing(ROOT)
        if existing is None:
            print("[coverage --check] 缺少 app/coverage_matrix.json，请先运行生成脚本", file=sys.stderr)
            return 1
        problems = []
        for key in ("k12_questions", "builtin_file_questions", "builtin_seed_questions",
                    "builtin_questions", "total_questions", "k12_topics",
                    "topics_with_questions", "topics_without_questions", "chapters_total",
                    "chapters_filled"):
            if existing["counts"].get(key) != matrix["counts"].get(key):
                problems.append(f"counts.{key}: 清单={existing['counts'].get(key)} 实测={matrix['counts'].get(key)}")
        for key, g in matrix["grid"].items():
            eg = existing["grid"].get(key, {})
            for f in ("cells_total", "cells_filled", "fill_rate"):
                if eg.get(f) != g[f]:
                    problems.append(f"grid.{key}.{f}: 清单={eg.get(f)} 实测={g[f]}")
        if problems:
            print("[coverage --check] 覆盖矩阵与现数据不一致：", file=sys.stderr)
            for p in problems:
                print(f"  ✗ {p}", file=sys.stderr)
            return 1
        print("[coverage --check] ✓ 覆盖矩阵与现数据一致")
        return 0

    json_path, md_path = write_outputs(matrix)
    print(f"[coverage_matrix] 写出 {json_path.relative_to(ROOT)}")
    print(f"[coverage_matrix] 写出 {md_path.relative_to(ROOT)}")
    print(f"[coverage_matrix] 总题数 {matrix['counts']['total_questions']}；"
          f"年级×学科格子填充率 {matrix['grid']['k12_stage_grade_subject']['fill_rate']}%；"
          f"章节填充率 {matrix['grid']['k12_chapter']['fill_rate']}%；"
          f"0 题章节 {matrix['gaps']['chapters_without_questions']['total']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
