#!/usr/bin/env python3
"""覆盖矩阵构建 / 一致性校验（Phase 2）。

- 无参数：重算覆盖矩阵，写出 ``app/coverage_matrix.json`` 与 ``docs/COVERAGE_MATRIX.md``，
  并把 headline 覆盖统计同步进 ``app/version_manifest.json`` 的 ``coverage`` 块。
- ``--check``：只校验现数据重算结果与已落盘的 matrix / manifest 一致，不一致退出码 1。

纯标准库，离线可跑。CI 在版本一致性校验后调用本脚本 ``--check``。
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import coverage_matrix as cm  # noqa: E402

MANIFEST = ROOT / "app" / "version_manifest.json"
MATRIX = ROOT / "app" / "coverage_matrix.json"


def _headline(matrix: dict) -> dict:
    gs = matrix["grid"]["k12_stage_grade_subject"]
    gss = matrix["grid"]["k12_stage_grade_subject_semester"]
    ch = matrix["grid"]["k12_chapter"]
    return {
        "schema_version": matrix["schema_version"],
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


def sync_manifest(matrix: dict) -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    manifest["coverage"] = _headline(matrix)
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_json(path: Path):
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def check(matrix: dict) -> list:
    problems = []
    existing = _load_json(MATRIX)
    if existing is None:
        return ["缺少 app/coverage_matrix.json，请先运行 build_coverage.py"]
    for key in ("cells_total", "cells_filled", "fill_rate"):
        if existing["grid"]["k12_stage_grade_subject"].get(key) != \
                matrix["grid"]["k12_stage_grade_subject"].get(key):
            problems.append(f"matrix grid.k12_stage_grade_subject.{key} 不一致")
    manifest = _load_json(MANIFEST)
    if manifest is None:
        problems.append("缺少 app/version_manifest.json")
        return problems
    cov = manifest.get("coverage")
    if cov is None:
        problems.append("version_manifest.json 缺少 coverage 块")
        return problems
    expect = _headline(matrix)
    for key, value in expect.items():
        if cov.get(key) != value:
            problems.append(f"manifest.coverage.{key} 不一致: 清单={cov.get(key)} 实测={value}")
    return problems


def main():
    check_only = "--check" in sys.argv
    matrix = cm.build_matrix(cm.APP_DIR)

    if check_only:
        problems = check(matrix)
        if problems:
            print("[build_coverage --check] 不一致：", file=sys.stderr)
            for p in problems:
                print(f"  ✗ {p}", file=sys.stderr)
            return 1
        print("[build_coverage --check] ✓ 覆盖矩阵与 manifest 一致")
        return 0

    cm.write_outputs(matrix, cm.APP_DIR, ROOT)
    sync_manifest(matrix)
    print(f"[build_coverage] 覆盖矩阵已写出；covered_questions={matrix['counts']['total_questions']}；"
          f"年级×学科填充率={matrix['grid']['k12_stage_grade_subject']['fill_rate']}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
