"""统一教育分类与题目元数据规范（taxonomy）。

本模块是题库 / 资源 / 计划等业务线共用的元数据口径，解决历史数据里
"学段、年级、学科、教材版本、题型、难度、来源、授权" 写法不统一、
知识点别名无法命中、章节跨教材对不上号的问题。

能力：
- 受控词表（vocabulary）：学段 / 年级 / 学科 / 地区 / 教材出版社 / 版本 /
  上下册 / 章节层级 / 知识点 / 题型 / 难度 / 来源 / 授权 / 审核状态
- 归一化：把历史数据里的各种写法映射到规范取值，无法识别时保留原值并打标
- 知识点别名 / 同义词：内置映射 + 可选 JSON 覆盖，规范名 ↔ 别名双向可查
- 教材章节映射：出版社 / 版本 / 学期 / 原始章节 → 规范章节路径
- 题目元数据校验：按规范结构产出记录并给出问题清单

纯标准库，零第三方依赖，不联网即可使用。
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

_LOCK = threading.RLock()

# ---------------------------------------------------------------------------
# 受控词表
# ---------------------------------------------------------------------------

# 学段规范取值（顺序即前端展示顺序）
STAGES = [
    "小学", "初中", "高中", "大学", "考研", "考公考编", "职业资格", "成人教育", "通用",
]

# 年级规范取值：学段 → 年级编号区间与标签
GRADE_BY_STAGE: Dict[str, Dict[str, Any]] = {
    "小学": {"range": (1, 6), "labels": ["一年级", "二年级", "三年级", "四年级", "五年级", "六年级"]},
    "初中": {"range": (7, 9), "labels": ["七年级", "八年级", "九年级"]},
    "高中": {"range": (10, 12), "labels": ["高一", "高二", "高三"]},
    "大学": {"range": (13, 16), "labels": ["大一", "大二", "大三", "大四"]},
    "通用": {"range": (0, 0), "labels": []},
}

# 学科规范取值：code → 规范名
SUBJECTS: Dict[str, str] = {
    "math": "数学", "chinese": "语文", "english": "英语", "physics": "物理",
    "chemistry": "化学", "biology": "生物", "history": "历史", "geography": "地理",
    "morality": "道德与法治", "politics": "思想政治", "science": "科学",
    "coding": "编程", "ai_literacy": "人工智能素养", "politics_kaoyan": "政治",
    "xingce": "行测", "shenlun": "申论", "zhice": "职测", "gongji": "公基",
    "gongwen": "公文写作", "interview": "面试", "english_kaoyan": "考研英语",
}

# 教材出版社 / 版本规范取值
PUBLISHERS = [
    "人教版", "北师大版", "华师大版", "苏教版", "苏科版", "沪教版", "冀教版",
    "湘教版", "鲁教版", "教科版", "外研版", "译林版", "语文版", "青岛版", "西师大版",
]

# 教学进度 / 学期规范取值
SEMESTERS = ["上", "下", "全"]

# 题型规范取值
QUESTION_TYPES = [
    "单选题", "多选题", "判断题", "填空题", "选择题", "计算题", "简答题",
    "解答题", "论述题", "作文题", "实验题", "阅读理解", "完形填空",
]

# 难度规范取值：编号 → 标签
DIFFICULTY_LEVELS: Dict[int, str] = {1: "基础", 2: "提高", 3: "拓展"}

# 题目来源 / 内容形态规范取值（不得把 AI 生成题包装成历年真题）
SOURCE_KINDS = [
    "官方真题", "官方公开题", "开源题库原题", "资料改编题", "AI原创模拟题",
    "模拟原创题", "用户自定义",
]

# 授权 / 许可证规范取值（仅做归类，具体条款以 LICENSE 与各资源声明为准）
LICENSES = [
    "MIT", "CC BY-NC 4.0", "CC BY 4.0", "CC BY-SA 4.0", "CC BY-NC-SA 4.0",
    "试题自由使用", "仅个人学习", "自定义非商业许可", "未知",
]

# 审核状态规范取值
REVIEW_STATES = ["待审核", "已审核", "已纠错", "已下线"]

# 题目记录字段规范（供文档、API 契约与校验使用）
TAXONOMY_SPEC: Dict[str, Dict[str, Any]] = {
    "id": {"type": "str", "required": True, "desc": "题目唯一标识"},
    "stage": {"type": "enum", "values": STAGES, "required": True, "desc": "学段"},
    "grade": {"type": "int", "required": False, "desc": "年级编号，0 表示不限/未知"},
    "subject": {"type": "enum", "values": list(SUBJECTS.values()), "required": True, "desc": "学科"},
    "region": {"type": "str", "required": False, "desc": "地区 / 考试地区（省 / 市 / 国家）"},
    "publisher": {"type": "enum", "values": PUBLISHERS, "required": False, "desc": "教材出版社"},
    "edition": {"type": "str", "required": False, "desc": "教材版本 / 修订批次 / 年份"},
    "semester": {"type": "enum", "values": SEMESTERS, "required": False, "desc": "上下册 / 学期"},
    "chapter": {"type": "str", "required": False, "desc": "章节路径（单元/章/节）"},
    "knowledge": {"type": "str", "required": False, "desc": "规范知识点名称"},
    "type": {"type": "enum", "values": QUESTION_TYPES, "required": True, "desc": "题型"},
    "difficulty": {"type": "int", "values": [1, 2, 3], "required": True, "desc": "难度编号"},
    "source": {"type": "str", "required": False, "desc": "来源名称"},
    "source_kind": {"type": "enum", "values": SOURCE_KINDS, "required": True, "desc": "内容形态"},
    "license": {"type": "enum", "values": LICENSES, "required": False, "desc": "授权归类"},
    "review_state": {"type": "enum", "values": REVIEW_STATES, "required": True, "desc": "审核状态"},
    "question": {"type": "str", "required": True, "desc": "题干"},
    "options": {"type": "list", "required": False, "desc": "选项列表"},
    "answer": {"type": "str", "required": False, "desc": "答案"},
    "explanation": {"type": "str", "required": False, "desc": "解析"},
}

# ---------------------------------------------------------------------------
# 归一化
# ---------------------------------------------------------------------------

_WS = re.compile(r"\s+")


def _norm_text(raw: Any) -> str:
    return _WS.sub("", str(raw or "")).strip().lower()


def normalize_stage(raw: Any) -> str:
    """学段归一化；无法识别时回落 '通用'。"""
    s = _norm_text(raw)
    if not s:
        return "通用"
    aliases = {
        "小学": ["小学", "小学阶段", "小学教育"],
        "初中": ["初中", "初中阶段", "七年级", "八年级", "九年级", "初一", "初二", "初三"],
        "高中": ["高中", "高中阶段", "高一", "高二", "高三"],
        "大学": ["大学", "本科", "大专"],
        "考研": ["考研", "研究生考试", "统考"],
        "考公考编": ["考公考编", "公考", "考公", "事业单位", "考编", "行测", "申论", "职测", "公基"],
        "职业资格": ["职业资格", "资格证", "考证"],
        "成人教育": ["成人教育", "成考", "自考", "继续教育"],
    }
    for canonical, keys in aliases.items():
        if any(k in s for k in keys):
            return canonical
    return str(raw).strip() or "通用"


def normalize_grade(raw: Any) -> int:
    """年级归一化为编号；无法识别返回 0。支持 '3' / '三年级' / '初一' / '13-16' 区间取下界。"""
    if raw is None:
        return 0
    if isinstance(raw, (int, float)):
        return int(raw)
    s = str(raw).strip()
    if not s:
        return 0
    if "-" in s:
        try:
            return int(s.split("-", 1)[0])
        except ValueError:
            return 0
    m = re.search(r"\d+", s)
    if m:
        return int(m.group(0))
    cn = {"初一": 7, "初二": 8, "初三": 9, "高一": 10, "高二": 11, "高三": 12,
          "大一": 13, "大二": 14, "大三": 15, "大四": 16}
    for k, v in cn.items():
        if k in s:
            return v
    return 0


def normalize_subject(raw: Any) -> str:
    """学科归一化；命中 code 或规范名/别名时返回规范名，否则保留去空白原值。"""
    s = _norm_text(raw)
    if not s:
        return "通用"
    for code, name in SUBJECTS.items():
        if code in s or _norm_text(name) == s:
            return name
    subject_aliases = {
        "数学": ["数学", "高数", "高等数学", "算术"],
        "语文": ["语文", "汉语"],
        "英语": ["英语", "英文"],
        "政治": ["政治", "马原", "毛中特", "思修", "时政"],
        "行测": ["行测", "行政职业能力测验", "行政能力测验"],
        "申论": ["申论"],
        "公基": ["公基", "公共基础知识"],
        "职测": ["职测", "职业能力倾向测验"],
    }
    for canonical, keys in subject_aliases.items():
        if any(k in s for k in keys):
            return canonical
    return str(raw).strip() or "通用"


def normalize_publisher(raw: Any) -> str:
    """教材出版社归一化；无法识别返回空串。"""
    s = _norm_text(raw)
    if not s:
        return ""
    for pub in PUBLISHERS:
        p = _norm_text(pub)
        if p == s or p in s or s in p:
            return pub
    return str(raw).strip()


def normalize_semester(raw: Any) -> str:
    """学期归一化；无法识别返回空串。"""
    s = _norm_text(raw)
    if not s:
        return ""
    if "上" in s or "一" in s or "first" in s:
        return "上"
    if "下" in s or "二" in s or "second" in s:
        return "下"
    if "全" in s or "全年" in s:
        return "全"
    return str(raw).strip()


def normalize_type(raw: Any) -> str:
    """题型归一化；无法识别回落 '解答题'。"""
    s = _norm_text(raw)
    if not s:
        return "解答题"
    type_aliases = {
        "单选题": ["单选", "单选题", "singlechoice"],
        "多选题": ["多选", "多选题", "multiplechoice"],
        "判断题": ["判断", "判断题", "truefalse"],
        "填空题": ["填空", "填空题"],
        "选择题": ["选择", "选择题"],
        "计算题": ["计算", "计算题", "运算题"],
        "简答题": ["简答", "简答题"],
        "解答题": ["解答", "解答题", "主观题", "问答"],
        "论述题": ["论述", "论述题"],
        "作文题": ["作文", "作文题"],
        "实验题": ["实验", "实验题"],
    }
    for canonical, keys in type_aliases.items():
        if any(k in s for k in keys):
            return canonical
    return str(raw).strip()


def normalize_difficulty(raw: Any) -> int:
    """难度归一化到 1-3；非法值回落 1。"""
    try:
        d = int(raw)
    except (TypeError, ValueError):
        s = _norm_text(raw)
        if s in ("基础", "易", "简单", "easy"):
            return 1
        if s in ("提高", "中", "medium"):
            return 2
        if s in ("拓展", "难", "竞赛", "hard", "challenge", "advanced"):
            return 3
        return 1
    return max(1, min(3, d))


def normalize_source_kind(raw: Any, is_ai: bool = False) -> str:
    """来源形态归一化；AI 生成题强制标记为 AI原创模拟题，禁止伪装真题。"""
    if is_ai:
        return "AI原创模拟题"
    s = _norm_text(raw)
    kind_aliases = {
        "官方真题": ["真题", "历年真题", "考试原题"],
        "官方公开题": ["公开题", "样题", "官方样题"],
        "开源题库原题": ["开源", "题库原题", "仓库原题"],
        "资料改编题": ["改编", "资料改编"],
        "模拟原创题": ["模拟", "原创", "练习题", "模拟题"],
        "用户自定义": ["自定义", "用户上传", "自建"],
    }
    for canonical, keys in kind_aliases.items():
        if any(k in s for k in keys):
            return canonical
    return "模拟原创题"


# ---------------------------------------------------------------------------
# 知识点别名 / 同义词
# ---------------------------------------------------------------------------

# 内置常见别名：canonical → [aliases]
_BUILTIN_ALIASES: Dict[str, List[str]] = {
    "一元一次方程": ["一次方程", "一元一次方程式", "linear equation"],
    "二元一次方程组": ["二元一次方程", "方程组", "联立方程"],
    "一元二次方程": ["二次方程", "一元二次方程式"],
    "分数运算": ["分数加减", "分数乘除", "分式运算"],
    "容斥问题": ["容斥原理", "集合计数", "包含排斥"],
    "图形推理": ["图形规律", "图形判断"],
    "唯物论": ["马原唯物论", "物质观", "哲学唯物论"],
    "光合作用": ["光合", "光合作用原理"],
    "长度单位": ["长度测量", "单位换算（长度）"],
    "周长": ["图形周长", "周长计算"],
    "一元一次不等式": ["不等式", "一次不等式"],
}

_alias_store: Dict[str, List[str]] = dict(_BUILTIN_ALIASES)
_reverse: Dict[str, str] = {}


def _rebuild_reverse() -> None:
    _reverse.clear()
    for canonical, aliases in _alias_store.items():
        _reverse[_norm_text(canonical)] = canonical
        for a in aliases:
            _reverse[_norm_text(a)] = canonical


_rebuild_reverse()


def register_aliases(mapping: Dict[str, Iterable[str]]) -> None:
    """注册一组知识点别名（canonical → 别名列表）。"""
    with _LOCK:
        for canonical, aliases in mapping.items():
            canon = str(canonical).strip()
            if not canon:
                continue
            bucket = _alias_store.setdefault(canon, [])
            for a in aliases:
                if a and str(a) not in bucket:
                    bucket.append(str(a))
        _rebuild_reverse()


def load_aliases_json(path: Path) -> int:
    """从 JSON 文件加载别名映射：{"规范名": ["别名1", "别名2"], ...}。返回加载条数。"""
    p = Path(path)
    if not p.exists():
        return 0
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return 0
    if not isinstance(data, dict):
        return 0
    register_aliases({k: list(v) for k, v in data.items()})
    return len(data)


def resolve_knowledge(name: str) -> Dict[str, Any]:
    """解析知识点名称。

    返回 {"canonical": 规范名, "aliases": 别名列表, "found": 是否命中别名表}。
    未命中时 canonical 为去空白后的原值。
    """
    raw = str(name or "").strip()
    if not raw:
        return {"canonical": "", "aliases": [], "found": False}
    canon = _reverse.get(_norm_text(raw))
    if canon:
        return {"canonical": canon, "aliases": list(_alias_store.get(canon, [])), "found": True}
    return {"canonical": raw, "aliases": [], "found": False}


def knowledge_synonyms(name: str) -> List[str]:
    """返回某知识点的全部同义说法（规范名 + 别名）。"""
    res = resolve_knowledge(name)
    out = [res["canonical"]] + res["aliases"]
    return [x for x in dict.fromkeys(out) if x]


# ---------------------------------------------------------------------------
# 教材章节映射
# ---------------------------------------------------------------------------

def map_chapter(publisher: str = "", edition: str = "", semester: str = "",
                raw_chapter: str = "") -> Dict[str, Any]:
    """把零散章节信息规整成规范章节路径。

    返回 {publisher, edition, semester, chapter, path}；path 为拼接后的可读路径。
    未提供的层级留空，path 不出现空段。
    """
    pub = normalize_publisher(publisher)
    sem = normalize_semester(semester)
    ed = str(edition or "").strip()
    chap = str(raw_chapter or "").strip()
    parts = [x for x in (pub, ed, sem, chap) if x]
    return {
        "publisher": pub, "edition": ed, "semester": sem, "chapter": chap,
        "path": " / ".join(parts),
    }


# ---------------------------------------------------------------------------
# 记录构建与校验
# ---------------------------------------------------------------------------

def build_record(question: Dict[str, Any], is_ai: bool = False) -> Dict[str, Any]:
    """把任意来源的题目规整为符合 TAXONOMY_SPEC 的元数据记录。

    保留题目原有业务字段（question/options/answer/explanation 等），
    同时补齐规范分类字段。无法识别的取值保留原值并在 validate 中提示。
    """
    q = question if isinstance(question, dict) else {}
    record: Dict[str, Any] = {
        "id": str(q.get("id") or ""),
        "stage": normalize_stage(q.get("stage") or q.get("exam")),
        "grade": normalize_grade(q.get("grade")),
        "subject": normalize_subject(q.get("subject")),
        "region": str(q.get("region") or "").strip(),
        "publisher": normalize_publisher(q.get("publisher")),
        "edition": str(q.get("edition") or q.get("version") or "").strip(),
        "semester": normalize_semester(q.get("semester") or q.get("term")),
        "chapter": str(q.get("chapter") or "").strip(),
        "knowledge": resolve_knowledge(q.get("knowledge") or "")["canonical"],
        "type": normalize_type(q.get("type")),
        "difficulty": normalize_difficulty(q.get("difficulty")),
        "source": str(q.get("source") or "").strip(),
        "source_kind": normalize_source_kind(q.get("source") or q.get("provenance"), is_ai=is_ai),
        "license": str(q.get("license") or "未知").strip(),
        "review_state": str(q.get("review_state") or "待审核").strip(),
        "question": str(q.get("question") or "").strip(),
        "options": list(q.get("options") or []),
        "answer": str(q.get("answer") or "").strip(),
        "explanation": str(q.get("explanation") or "").strip(),
    }
    # 透传业务扩展字段，避免规范层丢失原始信息
    for k in ("provenance", "source_para", "source_material", "is_choice", "tags"):
        if k in q:
            record[k] = q[k]
    return record


def validate_record(record: Dict[str, Any]) -> List[str]:
    """按 TAXONOMY_SPEC 校验记录，返回问题清单（空列表表示通过）。"""
    issues: List[str] = []
    for field, spec in TAXONOMY_SPEC.items():
        value = record.get(field)
        present = value not in (None, "", [], {})
        if spec.get("required") and not present:
            issues.append(f"缺少必填字段: {field}")
            continue
        if not present:
            continue
        if "values" in spec and value not in spec["values"]:
            issues.append(f"字段 {field} 取值不在受控词表: {value!r}")
    # 业务一致性提示
    if record.get("source_kind") == "官方真题" and record.get("review_state") == "待审核":
        issues.append("标记为官方真题但尚未审核，请注意来源真实性")
    if record.get("source_kind") == "AI原创模拟题" and "真题" in record.get("source", ""):
        issues.append("AI 生成题不得在来源中自称真题")
    return issues


def grade_label(grade: int) -> str:
    """年级编号 → 可读标签。"""
    for stage, info in GRADE_BY_STAGE.items():
        lo, hi = info["range"]
        if lo and lo <= grade <= hi:
            idx = grade - lo
            if 0 <= idx < len(info["labels"]):
                return info["labels"][idx]
    return str(grade) if grade else "不限"
