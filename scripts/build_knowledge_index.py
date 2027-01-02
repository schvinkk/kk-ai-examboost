#!/usr/bin/env python3
"""知识点静态索引构建 / 一致性校验（Phase 2）。

线上托管模式下 Supabase Edge 暂未提供 `/api/knowledge/search`，Worker 端需要一份
可直接消费的静态索引。本脚本遍历 K12 题库，经 `topicId` join `topics.json`，
按知识点聚合出题量与涉及的学段 / 学科 / 年级 / 章节，产物为
`app/knowledge_index.json`。

- 同名知识点合并；`count` 为该知识点挂在题目上的题量。
- `stages / subjects / grades / chapters` 均去重后排序。
- 条目按 `count` 降序、知识点名升序排列。

用法：
    python3 scripts/build_knowledge_index.py          # 重算并写出索引
    python3 scripts/build_knowledge_index.py --check   # 与现有文件比对，不一致退出码 1
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import coverage_matrix as cm  # noqa: E402

INDEX_PATH = ROOT / "app" / "knowledge_index.json"
SCHEMA_VERSION = "1.0"


def _current_git_commit():
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                             text=True, check=True, timeout=5)
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def build_index(app_dir: Path = cm.APP_DIR) -> dict:
    """聚合 K12 题目为知识点索引。返回可落盘的字典结构。"""
    records, _, _ = cm.load_k12(app_dir)
    bucket = {}
    for r in records:
        name = str(r.get("knowledge") or "").strip()
        if not name:
            continue
        it = bucket.setdefault(name, {
            "knowledge": name,
            "count": 0,
            "stages": set(),
            "subjects": set(),
            "grades": set(),
            "chapters": set(),
        })
        it["count"] += 1
        if r.get("stage"):
            it["stages"].add(r["stage"])
        if r.get("subject"):
            it["subjects"].add(r["subject"])
        if r.get("grade"):
            it["grades"].add(int(r["grade"]))
        if r.get("chapter"):
            it["chapters"].add(r["chapter"])

    items = []
    for it in bucket.values():
        items.append({
            "knowledge": it["knowledge"],
            "count": it["count"],
            "stages": sorted(it["stages"]),
            "subjects": sorted(it["subjects"]),
            "grades": sorted(it["grades"]),
            "chapters": sorted(it["chapters"]),
        })
    items.sort(key=lambda x: (-x["count"], x["knowledge"]))

    return {
        "schema_version": SCHEMA_VERSION,
        "source_commit": _current_git_commit(),
        "counts_total": sum(x["count"] for x in items),
        "items": items,
    }


def write_outputs(index: dict) -> None:
    INDEX_PATH.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_existing():
    if not INDEX_PATH.exists():
        return None
    try:
        return json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None


def _diff(fresh: dict, existing: dict) -> list:
    problems = []
    if existing is None:
        return ["缺少 app/knowledge_index.json，请先运行 build_knowledge_index.py"]
    if existing.get("schema_version") != fresh["schema_version"]:
        problems.append("schema_version 不一致")
    if existing.get("counts_total") != fresh["counts_total"]:
        problems.append(f"counts_total 不一致: 清单={existing.get('counts_total')} 实测={fresh['counts_total']}")
    old_items = {x["knowledge"]: x for x in existing.get("items", [])}
    new_items = {x["knowledge"]: x for x in fresh["items"]}
    if set(old_items) != set(new_items):
        problems.append(f"知识点条目集合不一致: 清单={len(old_items)} 实测={len(new_items)}")
        return problems
    for name, new in new_items.items():
        old = old_items[name]
        if old.get("count") != new["count"]:
            problems.append(f"条目 {name} count 不一致: 清单={old.get('count')} 实测={new['count']}")
        for field in ("stages", "subjects", "grades", "chapters"):
            if old.get(field) != new[field]:
                problems.append(f"条目 {name} {field} 不一致")
    return problems


def main():
    check_only = "--check" in sys.argv
    index = build_index(cm.APP_DIR)

    if check_only:
        problems = _diff(index, _load_existing())
        if problems:
            print("[build_knowledge_index --check] 不一致：", file=sys.stderr)
            for p in problems:
                print(f"  ✗ {p}", file=sys.stderr)
            return 1
        print("[build_knowledge_index --check] ✓ 知识点索引与现数据一致")
        return 0

    write_outputs(index)
    print(f"[build_knowledge_index] 写出 {INDEX_PATH.relative_to(ROOT)}；"
          f"条目 {len(index['items'])}，题量合计 {index['counts_total']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
