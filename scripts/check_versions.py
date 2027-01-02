#!/usr/bin/env python3
"""版本一致性校验脚本（纯标准库，离线可跑）。

校验内容：
1. app/version_manifest.json 中的 source_version 与 app/server.py 的 VERSION 一致；
2. 云端 Edge Function（supabase/functions/.../index.ts）里的 BANK_COMMIT 与
   清单 bank_commit 一致（避免云端长期固定指向旧提交）；
3. 清单中的关键文件全部存在；
4. data_bank / data_k12 题库快照的 SHA-256 与题量统计与清单一致。

用法：
    python3 scripts/check_versions.py           # 人读报告，不一致时退出码 1
    python3 scripts/check_versions.py --json  # 机器可读 JSON 输出

退出码：0 = 全部一致；1 = 存在不一致；2 = 清单/文件缺失等运行错误。
"""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "app" / "version_manifest.json"
SERVER_PY = ROOT / "app" / "server.py"
EDGE_TS = ROOT / "supabase" / "functions" / "examboost-data" / "index.ts"
MATRIX_JSON = ROOT / "app" / "coverage_matrix.json"
KNOWLEDGE_INDEX = ROOT / "app" / "knowledge_index.json"


def _sha256_files(paths):
    h = hashlib.sha256()
    for p in paths:
        h.update(p.read_bytes())
    return h.hexdigest()


def _iter_data_files():
    for d in (ROOT / "app" / "data_bank", ROOT / "app" / "data_k12"):
        if d.is_dir():
            yield from sorted(d.rglob("*.json"))


def _count_questions():
    bank = k12 = topics = deps = 0
    for f in (ROOT / "app" / "data_bank").rglob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            continue
        if isinstance(data, list):
            bank += len(data)
    k12_dir = ROOT / "app" / "data_k12"
    topics_path = k12_dir / "topics.json"
    deps_path = k12_dir / "dependencies.json"
    if topics_path.exists():
        topics = len(json.loads(topics_path.read_text(encoding="utf-8")))
    if deps_path.exists():
        deps_raw = json.loads(deps_path.read_text(encoding="utf-8"))
        deps = len(deps_raw) if isinstance(deps_raw, list) else len(deps_raw.get("dependencies", []))
    for f in (k12_dir / "questions").rglob("*.json") if (k12_dir / "questions").is_dir() else []:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            continue
        if isinstance(data, list):
            k12 += len(data)
        elif isinstance(data, dict):
            k12 += len(data.get("questions", []))
    return bank, k12, topics, deps


def load_manifest():
    if not MANIFEST.exists():
        raise FileNotFoundError(f"清单缺失: {MANIFEST}")
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def check_source_version(manifest, problems):
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', SERVER_PY.read_text(encoding="utf-8"), re.M)
    if not m:
        problems.append("server.py 中未找到 VERSION 常量")
        return None
    actual = m.group(1)
    expected = manifest.get("source_version")
    if actual != expected:
        problems.append(f"source_version 不一致: 清单={expected}, server.py={actual}")
    return actual


def check_bank_commit(manifest, problems):
    if not EDGE_TS.exists():
        problems.append(f"Edge Function 缺失: {EDGE_TS}")
        return None
    text = EDGE_TS.read_text(encoding="utf-8")
    m = re.search(r'const\s+BANK_COMMIT\s*=\s*"([0-9a-f]+)"', text)
    if not m:
        problems.append("index.ts 中未找到 BANK_COMMIT 常量")
        return None
    actual = m.group(1)
    expected = manifest.get("bank_commit")
    if actual != expected:
        problems.append(f"BANK_COMMIT 不一致: 清单={expected}, index.ts={actual}")
    return actual


def check_key_files(manifest, problems):
    missing = [f for f in manifest.get("key_files", []) if not (ROOT / f).exists()]
    for f in missing:
        problems.append(f"关键文件缺失: {f}")
    return missing


def check_coverage(manifest, problems):
    """manifest.coverage 块必须与 app/coverage_matrix.json 一致（Phase 2 数据厚度契约）。"""
    cov = manifest.get("coverage")
    if cov is None:
        problems.append("version_manifest.json 缺少 coverage 块")
        return
    if not MATRIX_JSON.exists():
        problems.append("缺少 app/coverage_matrix.json，请先运行 scripts/build_coverage.py")
        return
    try:
        matrix = json.loads(MATRIX_JSON.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
        problems.append(f"coverage_matrix.json 解析失败: {e}")
        return
    gs = matrix["grid"]["k12_stage_grade_subject"]
    gss = matrix["grid"]["k12_stage_grade_subject_semester"]
    ch = matrix["grid"]["k12_chapter"]
    expect = {
        "cells_total": gs["cells_total"],
        "cells_filled": gs["cells_filled"],
        "fill_rate": gs["fill_rate"],
        "semester_cells_total": gss["cells_total"],
        "semester_cells_filled": gss["cells_filled"],
        "semester_fill_rate": gss["fill_rate"],
        "chapter_cells_total": ch["cells_total"],
        "chapter_cells_filled": ch["cells_filled"],
        "chapter_fill_rate": ch["fill_rate"],
        "unpopulated_dimensions": [d["dimension"] for d in matrix["unpopulated_dimensions"]],
        "covered_questions": matrix["counts"]["total_questions"],
        "zero_grade_subject_cells": matrix["gaps"]["k12_grade_subject_zero"]["total"],
        "zero_chapters": matrix["gaps"]["chapters_without_questions"]["total"],
    }
    for key, value in expect.items():
        if cov.get(key) != value:
            problems.append(f"coverage.{key} 不一致: 清单={cov.get(key)} 实测={value}")


def check_knowledge_index(problems):
    """知识点静态索引必须与现数据一致（Worker 端检索契约）。"""
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import build_knowledge_index as bki
    except ImportError as e:
        problems.append(f"build_knowledge_index 导入失败: {e}")
        return
    if not KNOWLEDGE_INDEX.exists():
        problems.append("缺少 app/knowledge_index.json，请先运行 scripts/build_knowledge_index.py")
        return
    try:
        existing = json.loads(KNOWLEDGE_INDEX.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
        problems.append(f"knowledge_index.json 解析失败: {e}")
        return
    fresh = bki.build_index(bki.ROOT / "app")
    for p in bki._diff(fresh, existing):
        problems.append(f"knowledge_index: {p}")


def check_data_snapshot(manifest, problems):
    snap = manifest.get("data_snapshot", {})
    files = list(_iter_data_files())
    actual_hash = _sha256_files(files)
    expected_hash = snap.get("data_sha256")
    if expected_hash and actual_hash != expected_hash:
        problems.append(f"data_sha256 不一致: 清单={expected_hash}, 实测={actual_hash}")

    bank, k12, topics, deps = _count_questions()
    # 内置种子题 3 道计入 builtin_bank_questions
    builtin = bank + 3
    totals = {
        "builtin_bank_questions": builtin,
        "k12_questions": k12,
        "k12_topics": topics,
        "k12_dependencies": deps,
        "total_questions": builtin + k12,
    }
    for key, actual in totals.items():
        expected = snap.get(key)
        if expected is not None and actual != expected:
            problems.append(f"题库统计 {key} 不一致: 清单={expected}, 实测={actual}")
    return {"files": len(files), "sha256": actual_hash, **totals}


def current_git_commit():
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                             text=True, check=True, timeout=5)
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def main():
    as_json = "--json" in sys.argv
    try:
        manifest = load_manifest()
    except Exception as e:
        print(f"[版本校验] 运行错误: {e}", file=sys.stderr)
        return 2

    problems = []
    actual_version = check_source_version(manifest, problems)
    actual_commit = check_bank_commit(manifest, problems)
    missing = check_key_files(manifest, problems)
    snapshot = check_data_snapshot(manifest, problems)
    check_coverage(manifest, problems)
    check_knowledge_index(problems)
    git_commit = current_git_commit()

    report = {
        "ok": not problems,
        "source_version": actual_version,
        "manifest_source_version": manifest.get("source_version"),
        "bank_commit": actual_commit,
        "manifest_bank_commit": manifest.get("bank_commit"),
        "git_head": git_commit,
        "missing_files": missing,
        "snapshot": snapshot,
        "problems": problems,
    }

    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("=== 版本一致性校验 ===")
        print(f"源码版本: {actual_version} (清单 {manifest.get('source_version')})")
        print(f"BANK_COMMIT: {actual_commit}")
        print(f"git HEAD: {git_commit or '不可用（非 git 环境）'}")
        print(f"数据文件数: {snapshot['files']}  SHA-256: {snapshot['sha256'][:16]}…")
        print(f"题库统计: 内置 {snapshot['builtin_bank_questions']} + K12 {snapshot['k12_questions']} "
              f"= {snapshot['total_questions']} 题；知识点 {snapshot['k12_topics']}；先修关系 {snapshot['k12_dependencies']}")
        if problems:
            print("\n不一致项:")
            for p in problems:
                print(f"  ✗ {p}")
            return 1
        print("\n✓ 全部一致")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
