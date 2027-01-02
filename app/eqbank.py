"""题库层：内置题库（data_bank/）+ K12 图谱题库（data_k12/）+ 用户自定义 + AI 生成，统一查询与抽题。"""
import collections
import json
import random
import re
import threading
from pathlib import Path
from typing import Any, Dict

import edata
import ek12
import etaxonomy

# 知识点下拉默认每页条数（仅用于旧版 facets/v2 兼容字段；真实分页走 search_knowledge）
KNOWLEDGE_PAGE_LIMIT = 50

# 内置题库目录（随仓库分发）
BANK_DIR_NAME = "data_bank"

# 兼容旧版：内置示例题，保证 data_bank/ 缺失时也能跑起来
SEED_QUESTIONS = [
    {
        "id": "kg_000", "stage": "考公考编", "subject": "行测", "type": "数量关系",
        "knowledge": "容斥问题",
        "question": "某班有 40 名学生，其中 25 人会游泳，18 人会打篮球，既会游泳又会打篮球的有 10 人。问既不会游泳也不会打篮球的有几人？",
        "options": ["A. 5", "B. 6", "C. 7", "D. 8"], "answer": "C",
        "explanation": "容斥原理：至少会一项的有 25 + 18 - 10 = 33 人，故两项都不会的有 40 - 33 = 7 人。选 C。",
        "difficulty": 1, "source": "模拟原创题",
    },
    {
        "id": "kg_000b", "stage": "考公考编", "subject": "行测", "type": "判断推理",
        "knowledge": "图形推理",
        "question": "从所给四个选项中，选择最合适的一个填入问号处，使之呈现一定规律：第一行 ○△□，第二行 △□○，第三行 □○？",
        "options": ["A. ○", "B. △", "C. □", "D. 无法确定"], "answer": "A",
        "explanation": "每行都是 ○△□ 三个图形的循环排列，第三行已有 □○，缺 ○。选 A。",
        "difficulty": 1, "source": "模拟原创题",
    },
    {
        "id": "ky_000", "stage": "考研", "subject": "政治", "type": "单选题",
        "knowledge": "马原·唯物论",
        "question": "马克思主义哲学认为，物质的唯一特性是？",
        "options": ["A. 运动性", "B. 客观实在性", "C. 可知性", "D. 矛盾性"], "answer": "B",
        "explanation": "列宁指出物质的唯一特性是客观实在性，它存在于人的意识之外，可以为人的意识所反映。选 B。",
        "difficulty": 1, "source": "模拟原创题",
    },
]

_lock = threading.RLock()


class QuestionBank:
    def __init__(self, app_dir: Path, store: "edata.Store"):
        self.app_dir = Path(app_dir)
        self.store = store
        self.k12 = ek12.K12Bank(app_dir)
        self._builtin = []
        self._index = {}
        # 加载知识点别名表（可选文件，缺失不影响运行）
        etaxonomy.load_aliases_json(self.app_dir / "taxonomy_aliases.json")
        self.reload_builtin()

    # ---------- 内置题库 ----------
    def reload_builtin(self):
        items = []
        seen = set()
        bank_dir = self.app_dir / BANK_DIR_NAME
        files = sorted(bank_dir.glob("*.json")) if bank_dir.is_dir() else []
        for f in files:
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                continue
            if not isinstance(data, list):
                continue
            for q in data:
                norm = normalize(q, f.stem)
                if norm and norm["id"] not in seen:
                    seen.add(norm["id"])
                    items.append(norm)
        for q in SEED_QUESTIONS:
            norm = normalize(q, "seed")
            if norm and norm["id"] not in seen:
                seen.add(norm["id"])
                items.append(norm)
        self._builtin = items
        self._index = _build_index(items)

    def builtin_count(self):
        return len(self._builtin)

    # ---------- 用户题库 ----------
    def user_questions(self):
        custom = self.store.load(edata.F_QCUSTOM, [])
        ai = self.store.load(edata.F_QAI, [])
        out = []
        for src, arr in (("custom", custom), ("ai", ai)):
            for q in arr:
                norm = normalize(q, src)
                if norm:
                    out.append(norm)
        return out

    def add_user_questions(self, questions, source="custom"):
        """入库一批题，返回 (新增数, 跳过数)。"""
        key = edata.F_QCUSTOM if source == "custom" else edata.F_QAI
        with _lock:
            existing = self.store.load(key, [])
            have = {q.get("id") for q in existing if isinstance(q, dict)}
            added = skipped = 0
            for q in questions:
                norm = normalize(q, source)
                if not norm or norm["id"] in have:
                    skipped += 1
                    continue
                have.add(norm["id"])
                existing.append(norm)
                added += 1
            self.store.save(key, existing)
            return added, skipped

    def delete_user_question(self, qid):
        with _lock:
            removed = 0
            for key in (edata.F_QCUSTOM, edata.F_QAI):
                arr = self.store.load(key, [])
                new = [q for q in arr if not (isinstance(q, dict) and q.get("id") == qid)]
                if len(new) != len(arr):
                    removed += len(arr) - len(new)
                    self.store.save(key, new)
            return removed

    # ---------- 查询 ----------
    def all_questions(self, include_user=True):
        items = list(self._builtin)
        if self.k12.available():
            items.extend(self.k12.all_questions())
        if include_user:
            ids = {q["id"] for q in items}
            for q in self.user_questions():
                if q["id"] not in ids:
                    items.append(q)
        return items

    def query(self, stage="", subject="", qtype="", knowledge="", difficulty=0,
              keyword="", source_filter="", grade="", chapter="", limit=0, exclude_ids=None):
        items = self.all_questions()
        if source_filter == "builtin":
            ids = {q["id"] for q in self._builtin}
            items = [q for q in items if q["id"] in ids]
        elif source_filter == "user":
            ids = {q["id"] for q in self.user_questions()}
            items = [q for q in items if q["id"] in ids]
        if stage:
            items = [q for q in items if q["stage"] == stage]
        if grade:
            items = [q for q in items if grade_matches(q.get("grade"), grade)]
        if subject:
            items = [q for q in items if q["subject"] == subject]
        if chapter:
            items = [q for q in items if chapter == q.get("chapter", "") or chapter in q.get("chapter", "")]
        if qtype:
            items = [q for q in items if q["type"] == qtype]
        if knowledge:
            items = [q for q in items if knowledge in q["knowledge"]]
        if difficulty:
            items = [q for q in items if q["difficulty"] == difficulty]
        if keyword:
            kw = keyword.strip()
            items = [q for q in items if kw in q["question"] or kw in q["knowledge"]
                     or kw in q.get("explanation", "")]
        if exclude_ids:
            ex = set(exclude_ids)
            items = [q for q in items if q["id"] not in ex]
        if limit and limit > 0:
            items = items[:limit]
        return items

    def facets(self, stage="", subject=""):
        """旧版层级统计（保持向后兼容）：学段/科目/题型/知识点。"""
        items = self.all_questions()
        if stage:
            items = [q for q in items if q["stage"] == stage]
        if subject:
            items = [q for q in items if q["subject"] == subject]
        out = {"stages": {}, "subjects": {}, "types": {}, "knowledge": {}, "total": len(items)}
        for q in items:
            out["stages"][q["stage"]] = out["stages"].get(q["stage"], 0) + 1
            key = f'{q["stage"]}/{q["subject"]}'
            out["subjects"][key] = out["subjects"].get(key, 0) + 1
            out["types"][q["type"]] = out["types"].get(q["type"], 0) + 1
            if q["knowledge"]:
                out["knowledge"][q["knowledge"]] = out["knowledge"].get(q["knowledge"], 0) + 1
        return out

    @staticmethod
    def _knowledge_counts(items):
        """聚合知识点出现次数；别名经 etaxonomy 合并到规范名。"""
        counts = {}
        for q in items:
            kp = etaxonomy.resolve_knowledge(q.get("knowledge") or "")["canonical"]
            if not kp:
                continue
            counts[kp] = counts.get(kp, 0) + 1
        return counts

    def search_knowledge(self, q="", stage="", subject="", grade="", chapter="",
                         limit=20, offset=0):
        """知识点真正可检索、可分页。

        返回 {items: [{knowledge, count}], total, limit, offset, has_more,
              query, suggestions}。别名命中会归并到规范名；无结果时给出
        相近条件建议（可用学段/科目/章节）与别名提示。
        """
        base = self.all_questions()
        if stage:
            base = [q for q in base if q.get("stage") == stage]
        if subject:
            base = [q for q in base if q.get("subject") == subject]
        if grade:
            base = [q for q in base if grade_matches(q.get("grade"), grade)]
        if chapter:
            base = [q for q in base if chapter == q.get("chapter", "")
                    or chapter in q.get("chapter", "")]
        counts = self._knowledge_counts(base)

        kw = str(q or "").strip().lower()
        matched = list(counts.items())
        if kw:
            def _hit(name):
                if kw in name.lower():
                    return True
                for syn in etaxonomy.knowledge_synonyms(name):
                    if kw in syn.lower():
                        return True
                # 反向：用户输入的是别名，也能命中规范名
                if etaxonomy.resolve_knowledge(kw)["found"]:
                    return etaxonomy.resolve_knowledge(kw)["canonical"] == name
                return False
            matched = [(k, c) for k, c in matched if _hit(k)]

        matched.sort(key=lambda kv: (-kv[1], kv[0]))
        total = len(matched)
        offset = max(0, int(offset or 0))
        limit = max(1, min(200, int(limit or 20)))
        page = matched[offset:offset + limit]
        has_more = offset + limit < total

        suggestions: Dict[str, Any] = {"stages": [], "subjects": [], "chapters": [], "alias_hint": ""}
        if total == 0:
            # 相近条件：当前范围里实际存在的学段/科目/章节
            for s in sorted({x.get("stage", "") for x in base if x.get("stage")}):
                suggestions["stages"].append(s)
            for s in sorted({x.get("subject", "") for x in base if x.get("subject")}):
                suggestions["subjects"].append(s)
            for c in sorted({x.get("chapter", "") for x in base if x.get("chapter")}):
                suggestions["chapters"].append(c)
            resolved = etaxonomy.resolve_knowledge(kw)
            if resolved["found"]:
                suggestions["alias_hint"] = (
                    f"“{kw}”对应规范知识点“{resolved['canonical']}”，但当前范围内未收录该知识点。")
            else:
                suggestions["alias_hint"] = "未找到匹配知识点，可放宽学段/科目/章节后重试。"

        return {
            "items": [{"knowledge": k, "count": c} for k, c in page],
            "total": total, "limit": limit, "offset": offset,
            "has_more": has_more, "query": kw, "suggestions": suggestions,
        }

    def facets_v2(self, stage="", subject="", grade="", chapter="", qtype="",
               difficulty=0, keyword="", source_filter="", knowledge="",
               kp_limit=0, kp_offset=0):
        """返回学段/年级/科目/章节/知识点/题型/难度的层级统计，供分步选题器。

        每一层只受「上一层」条件约束，例如选完学段和年级后，科目与章节只列出当前
        年级真实有题的选项；前端据此级联，不会出现选了却 0 题的选项。
        """
        def _aggregate(items, key, min_count=0):
            out = {}
            for q in items:
                v = key(q)
                if not v:
                    continue
                out[v] = out.get(v, 0) + 1
            return {k: v for k, v in out.items() if v >= min_count}

        def _sort_dict(d):
            return dict(sorted(d.items(), key=lambda kv: (-kv[1], str(kv[0]))))

        all_items = self.all_questions()
        out = {
            "stages": _sort_dict(_aggregate(all_items, lambda q: q.get("stage", ""))),
            "subjects": {},
            "grades": {},
            "chapters": {},
            "knowledge": {},
            "types": {},
            "difficulties": {},
            "total": 0,
            "total_bank": len(all_items),
        }
        # 学段池（科目/年级只受学段影响）
        stage_items = [q for q in all_items if not stage or q.get("stage") == stage]
        # 科目列表：用当前学段（和年级，如果选了）统计
        subj_scope = stage_items
        if grade:
            subj_scope = [q for q in subj_scope if grade_matches(q.get("grade"), grade)]
        subj_counts = {}
        for q in subj_scope:
            k = f'{q.get("stage", "")}/{q.get("subject", "")}'
            subj_counts[k] = subj_counts.get(k, 0) + 1
        # 若选了某个科目，要保证即使 0 题也保留当前选项；同时列出该学段所有科目（不受当前科目限制）供切换
        out["subjects"] = _sort_dict(_aggregate(subj_scope, lambda q: f'{q.get("stage", "")}/{q.get("subject", "")}'))

        # 年级只受学段约束（不因已选科目而消失）
        out["grades"] = {str(k): v for k, v in _sort_dict(_aggregate(stage_items, lambda q: q.get("grade") or "")).items()}

        # 章节/知识点池：学段+年级+科目
        base = [q for q in stage_items if not subject or q.get("subject") == subject]
        if grade:
            base = [q for q in base if grade_matches(q.get("grade"), grade)]
        # 章节不受已选章节影响
        out["chapters"] = _sort_dict(_aggregate(base, lambda q: q.get("chapter", "")))
        # 知识点只受年级/章节影响
        kp_items = [q for q in base if not chapter or chapter == q.get("chapter", "") or chapter in q.get("chapter", "")]
        kp = self._knowledge_counts(kp_items)
        kp = dict(sorted(kp.items(), key=lambda kv: (-kv[1], str(kv[0]))))
        # 分页：旧版响应字段 knowledge 保留为"当前页"（避免前端拿不到选项），
        # 真实总数与分页元数据走 _knowledge_total / knowledge_* 字段。
        kp_limit = max(1, kp_limit or KNOWLEDGE_PAGE_LIMIT)
        kp_offset = max(0, kp_offset or 0)
        kp_keys = list(kp.keys())
        kp_page = kp_keys[kp_offset:kp_offset + kp_limit]
        out["knowledge"] = {k: kp[k] for k in kp_page}
        out["_knowledge_total"] = len(kp)
        out["knowledge_limit"] = kp_limit
        out["knowledge_offset"] = kp_offset
        out["knowledge_has_more"] = kp_offset + kp_limit < len(kp)
        out["knowledge_query"] = knowledge

        # 题型/难度受学段+年级+科目+章节约束
        typed = [q for q in kp_items if not qtype or q.get("type") == qtype]
        out["types"] = _sort_dict(_aggregate(kp_items, lambda q: q.get("type", "")))
        out["difficulties"] = {str(k): v for k, v in _sort_dict(
            _aggregate([q for q in kp_items if not qtype or q.get("type") == qtype],
                       lambda q: q.get("difficulty") or 0)).items()}
        # 最终命中题量（包含知识点/关键词/来源/难度）
        final = typed
        if knowledge:
            target = etaxonomy.resolve_knowledge(knowledge)["canonical"]
            final = [q for q in final if
                     etaxonomy.resolve_knowledge(q.get("knowledge", ""))["canonical"] == target]
        if difficulty:
            final = [q for q in final if q.get("difficulty") == difficulty]
        if keyword:
            kw = keyword.strip()
            final = [q for q in final if kw in q.get("question", "") or kw in q.get("knowledge", "")
                     or kw in q.get("explanation", "")]
        if source_filter == "user":
            ids = {q["id"] for q in self.user_questions()}
            final = [q for q in final if q["id"] in ids]
        out["total"] = len(final)
        return out

    def get(self, qid):
        for q in self.all_questions():
            if q["id"] == qid:
                return q
        return None

    # ---------- 覆盖概览（Phase 2：数据厚度可检验） ----------
    @staticmethod
    def _subject_hit(q, subject):
        if not subject:
            return True
        if q.get("subject") == subject:
            return True
        if q.get("k12_subject") == subject:
            return True
        # 学科代码 → 规范名（K12），兼容前端传 code
        for code, name in ek12.SUBJECTS:
            if subject == code and q.get("subject") == name:
                return True
        return False

    def coverage_summary(self, grade="", subject="", semester="", chapter=""):
        """统计某一切片的题量 / 章节数 / 知识点数，并给出覆盖预警。

        返回字段（只增不改既有接口）：
        - query: 回显筛选条件
        - questions: 命中题量
        - chapters: 命中章节数
        - knowledge_points: 命中知识点数
        - questions_by_chapter: 各章节题量（章节 → 题数）
        - warnings: 覆盖预警列表（{code, message, detail}）
        - suggestions: 可放宽的相近条件（学段 / 年级 / 学科 / 章节）
        """
        pool = self.all_questions()
        if grade:
            pool = [q for q in pool if grade_matches(q.get("grade"), grade)]
        if subject:
            pool = [q for q in pool if self._subject_hit(q, subject)]
        if semester:
            pool = [q for q in pool if str(q.get("semester") or "").strip() == semester]
        if chapter:
            pool = [q for q in pool if chapter == q.get("chapter", "")
                    or chapter in q.get("chapter", "")]

        chapters = sorted({q.get("chapter", "") for q in pool if q.get("chapter")})
        knowledge = sorted({q.get("knowledge", "") for q in pool if q.get("knowledge")})
        by_chapter = collections.Counter(q.get("chapter", "") for q in pool if q.get("chapter"))
        thin = sorted(((c, n) for c, n in by_chapter.items() if n < 3),
                      key=lambda kv: (kv[1], kv[0]))

        warnings = []
        if not pool:
            warnings.append({
                "code": "empty_slice",
                "message": "当前筛选条件下没有题目。",
                "detail": "可放宽年级 / 学科 / 上下册 / 章节后重试；内置题库与 K12 题库分开统计。",
            })
        else:
            if len(pool) < 20:
                warnings.append({
                    "code": "thin_slice",
                    "message": f"该切片仅 {len(pool)} 题，不足以组一套 20 题的试卷。",
                    "detail": "建议放宽到同册相邻章节，或同学段同学科的其他年级。",
                })
            if thin:
                warnings.append({
                    "code": "thin_chapter",
                    "message": f"有 {len(thin)} 个章节题量少于 3 题，难以独立成卷。",
                    "detail": "题量最少的章节：" + "；".join(f"{c}（{n} 题）" for c, n in thin[:5]),
                })

        suggestions = {
            "grades": sorted({str(q.get("grade") or "") for q in pool if q.get("grade")}),
            "subjects": sorted({q.get("subject", "") for q in pool if q.get("subject")}),
            "chapters": chapters[:20],
        }
        return {
            "query": {"grade": str(grade or ""), "subject": str(subject or ""),
                      "semester": str(semester or ""), "chapter": str(chapter or "")},
            "questions": len(pool),
            "chapters": len(chapters),
            "knowledge_points": len(knowledge),
            "questions_by_chapter": dict(by_chapter.most_common()),
            "warnings": warnings,
            "suggestions": suggestions,
        }

    def pick(self, filters, count=1, exclude_ids=None, shuffle=True):
        """按条件抽题。默认不重复抽（排除已答过的），抽完自动重置。"""
        pool = self.query(**filters, exclude_ids=exclude_ids)
        if not pool:
            pool = self.query(**filters)
        if not pool:
            return []
        if shuffle:
            random.shuffle(pool)
        return pool[:max(1, count)]


def grade_matches(raw_grade, spec):
    """年级匹配：支持单个年级（"3"）和区间（"13-16"）；无年级字段的题不匹配。"""
    try:
        g = int(raw_grade or 0)
    except (TypeError, ValueError):
        return False
    if not g:
        return False
    spec = str(spec or "").strip()
    if not spec:
        return True
    try:
        if "-" in spec:
            lo, hi = spec.split("-", 1)
            return int(lo) <= g <= int(hi)
        return g == int(spec)
    except (TypeError, ValueError):
        return True


def normalize(q, fallback_tag="q"):
    """把任意来源的题目规整成统一结构；无效题返回 None。"""
    if not isinstance(q, dict):
        return None
    text = str(q.get("question") or "").strip()
    if not text:
        return None
    options = q.get("options") or []
    if not isinstance(options, list):
        options = []
    options = [str(o).strip() for o in options if str(o).strip()]
    raw_answer = str(q.get("answer") or "").strip()
    up = raw_answer.upper()
    # 单选：有选项且答案是单个字母；其余题型（多选/填空/解答/判断）保留完整答案文本，不再截断
    single_choice = bool(options) and bool(re.fullmatch(r"[A-F]", up))
    if single_choice:
        answer = up
    else:
        answer = raw_answer
    try:
        diff = int(q.get("difficulty") or 1)
    except (TypeError, ValueError):
        diff = 1
    diff = max(1, min(3, diff))
    stage = str(q.get("stage") or q.get("exam") or "通用").strip() or "通用"
    subject = str(q.get("subject") or stage).strip() or "通用"
    qtype = str(q.get("type") or "").strip()
    if not qtype:
        if single_choice:
            qtype = "单选题"
        elif options and re.fullmatch(r"[A-F]{2,6}", up):
            qtype = "多选题"
        elif options:
            qtype = "选择题"
        else:
            qtype = "解答题"
    knowledge = str(q.get("knowledge") or "").strip()
    return {
        "id": str(q.get("id") or f"{fallback_tag}_{abs(hash(text)) % 10**9}"),
        "stage": stage,
        "grade": q.get("grade") or 0,
        "chapter": str(q.get("chapter") or "").strip(),
        "semester": str(q.get("semester") or q.get("term") or "").strip(),
        "subject": subject,
        "type": qtype,
        "knowledge": knowledge,
        "question": text,
        "options": options,
        "answer": answer,
        "explanation": str(q.get("explanation") or "").strip(),
        "difficulty": diff,
        "source": str(q.get("source") or "模拟原创题").strip(),
        "is_choice": single_choice,
        "provenance": str(q.get("provenance") or "").strip(),
        "source_para": str(q.get("source_para") or "").strip(),
        "source_material": str(q.get("source_material") or "").strip(),
    }


def _build_index(items):
    idx = {}
    for q in items:
        idx.setdefault(q["subject"], []).append(q)
    return idx
