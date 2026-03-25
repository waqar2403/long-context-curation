#!/usr/bin/env python3
"""
Step 5 — Task Validation & Export

Reads enriched task manifests, runs structural and quality checks,
filters out anything that doesn't meet the bar, and writes the
final task set ready for Gemini CLI evaluation.

Validation checks:
  V1  All required schema fields present
  V2  instance_id matches SWE-bench format (owner__repo-PR)
  V3  base_commit is a 40-char hex SHA
  V4  Gold patch file exists and is non-empty
  V5  At least one fail_to_pass test identifier present
  V6  Environment runtime is known
  V7  Contamination date is post-cutoff
  V8  Problem statement >= 50 chars
  V9  At least one reasoning_type classified
  V10 Difficulty tier is valid

Usage:
    python validate_tasks.py [--input-dir output/enriched_tasks]
                             [--out-dir output/validated_tasks]
"""

import argparse
import json
import os
import re
from datetime import datetime, timezone

# ── validation rules ─────────────────────────────────────────────────

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
INSTANCE_ID_RE = re.compile(r"^[\w.-]+__[\w.-]+-\d+$")
VALID_TIERS = {"medium", "hard", "expert"}
VALID_RUNTIMES = {"node", "python", "go", "rust", "java"}

REQUIRED_TOP_KEYS = [
    "schema_version", "instance_id", "repo", "problem", "gold_patch",
    "provenance", "environment", "validation", "context",
    "classification", "contamination", "difficulty_signals",
]

REQUIRED_REPO_KEYS = ["full_name", "url", "base_commit", "primary_language"]
REQUIRED_PROBLEM_KEYS = ["statement", "source", "source_url", "source_id"]
REQUIRED_PROVENANCE_KEYS = ["pr_number", "pr_url", "pr_merged_at",
                            "issue_number", "issue_url"]


def validate_task(task: dict, task_dir: str) -> list[str]:
    """Return list of validation errors. Empty = pass."""
    errors: list[str] = []

    for key in REQUIRED_TOP_KEYS:
        if key not in task:
            errors.append(f"V1: missing top-level key '{key}'")

    iid = task.get("instance_id", "")
    if not INSTANCE_ID_RE.match(iid):
        errors.append(f"V2: instance_id '{iid}' doesn't match SWE-bench format")

    commit = task.get("repo", {}).get("base_commit", "")
    if not SHA_RE.match(commit):
        errors.append(f"V3: base_commit '{commit[:20]}…' is not a valid SHA")

    patch_path = os.path.join(task_dir, "gold.patch")
    if not os.path.exists(patch_path):
        errors.append("V4: gold.patch file missing")
    elif os.path.getsize(patch_path) == 0:
        errors.append("V4: gold.patch file is empty")

    ftp = task.get("validation", {}).get("fail_to_pass", [])
    if not ftp:
        errors.append("V5: no fail_to_pass test identifiers")

    rt = task.get("environment", {}).get("runtime", "")
    if rt not in VALID_RUNTIMES:
        errors.append(f"V6: unknown runtime '{rt}'")

    cutoff_safe = task.get("contamination", {}).get("training_cutoff_safe", False)
    if not cutoff_safe:
        errors.append("V7: PR merged before training cutoff")

    stmt = task.get("problem", {}).get("statement", "")
    if len(stmt) < 50:
        errors.append(f"V8: problem statement too short ({len(stmt)} chars)")

    reasoning = task.get("classification", {}).get("reasoning_types", [])
    if not reasoning:
        errors.append("V9: no reasoning_types classified")

    tier = task.get("classification", {}).get("difficulty_tier", "")
    if tier not in VALID_TIERS:
        errors.append(f"V10: invalid difficulty_tier '{tier}'")

    for key in REQUIRED_REPO_KEYS:
        if key not in task.get("repo", {}):
            errors.append(f"V1: missing repo.{key}")

    for key in REQUIRED_PROBLEM_KEYS:
        if key not in task.get("problem", {}):
            errors.append(f"V1: missing problem.{key}")

    for key in REQUIRED_PROVENANCE_KEYS:
        if key not in task.get("provenance", {}):
            errors.append(f"V1: missing provenance.{key}")

    return errors


# ── main ─────────────────────────────────────────────────────────────

def validate_all(input_dir: str, out_dir: str) -> None:
    index_path = os.path.join(input_dir, "index.json")
    if not os.path.exists(index_path):
        print(f"  [error] No index.json in {input_dir}")
        return

    with open(index_path) as f:
        index = json.load(f)

    os.makedirs(out_dir, exist_ok=True)
    passed: list[dict] = []
    failed: list[dict] = []

    for entry in index["tasks"]:
        iid = entry["instance_id"]
        task_dir = os.path.join(input_dir, iid)
        manifest_path = os.path.join(task_dir, "manifest.json")

        if not os.path.exists(manifest_path):
            failed.append({"instance_id": iid, "errors": ["manifest.json not found"]})
            continue

        with open(manifest_path) as f:
            task = json.load(f)

        errors = validate_task(task, task_dir)

        if errors:
            print(f"  [FAIL] {iid}:")
            for e in errors:
                print(f"         - {e}")
            failed.append({"instance_id": iid, "errors": errors})
        else:
            print(f"  [PASS] {iid}")
            dest_dir = os.path.join(out_dir, iid)
            os.makedirs(dest_dir, exist_ok=True)

            import shutil
            for fname in os.listdir(task_dir):
                src = os.path.join(task_dir, fname)
                dst = os.path.join(dest_dir, fname)
                if os.path.isfile(src):
                    shutil.copy2(src, dst)

            passed.append(task)

    final_index = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": input_dir,
        "total_passed": len(passed),
        "total_failed": len(failed),
        "difficulty_distribution": {},
        "language_distribution": {},
        "task_type_distribution": {},
        "reasoning_type_distribution": {},
        "tasks": [],
    }

    for t in passed:
        diff = t["classification"]["difficulty_tier"]
        final_index["difficulty_distribution"][diff] = (
            final_index["difficulty_distribution"].get(diff, 0) + 1
        )
        lang = t["repo"].get("primary_language", "Unknown")
        final_index["language_distribution"][lang] = (
            final_index["language_distribution"].get(lang, 0) + 1
        )
        tt = t["classification"]["task_type"]
        final_index["task_type_distribution"][tt] = (
            final_index["task_type_distribution"].get(tt, 0) + 1
        )
        for rt in t["classification"].get("reasoning_types", []):
            final_index["reasoning_type_distribution"][rt] = (
                final_index["reasoning_type_distribution"].get(rt, 0) + 1
            )
        final_index["tasks"].append({
            "instance_id": t["instance_id"],
            "repo": t["repo"]["full_name"],
            "task_type": tt,
            "difficulty": diff,
            "reasoning_types": t["classification"]["reasoning_types"],
            "files_changed": t["gold_patch"]["files_changed"],
            "primary_language": t["repo"]["primary_language"],
            "has_patch": True,
        })

    with open(os.path.join(out_dir, "index.json"), "w") as f:
        json.dump(final_index, f, indent=2)

    validation_report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_input": len(index["tasks"]),
        "total_passed": len(passed),
        "total_failed": len(failed),
        "pass_rate": round(len(passed) / max(len(index["tasks"]), 1) * 100, 1),
        "failures": failed,
    }
    with open(os.path.join(out_dir, "validation_report.json"), "w") as f:
        json.dump(validation_report, f, indent=2)

    print(f"\n{'='*60}")
    print(f"  Validation Summary")
    print(f"{'='*60}")
    print(f"  Input:   {len(index['tasks'])} tasks")
    print(f"  Passed:  {len(passed)}")
    print(f"  Failed:  {len(failed)}")
    print(f"  Rate:    {validation_report['pass_rate']}%")
    print(f"  Output:  {out_dir}/")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Validate and export final tasks")
    parser.add_argument("--input-dir", default="output/enriched_tasks")
    parser.add_argument("--out-dir", default="output/validated_tasks")
    args = parser.parse_args()
    validate_all(args.input_dir, args.out_dir)
