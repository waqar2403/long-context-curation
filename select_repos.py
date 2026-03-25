#!/usr/bin/env python3
"""
Step 2 — Repository Selection

Takes the ranked repos.json from discover_repos.py and applies
language-diversity quotas to select the final 30-50 repositories.

Usage:
    python select_repos.py [--input output/repos.json] [--out output/selected_repos.json]
"""

import argparse
import json
import os
from datetime import datetime, timezone

LANGUAGE_QUOTAS = {
    "TypeScript":  {"min": 8,  "max": 12},
    "JavaScript":  {"min": 0,  "max": 4},
    "Python":      {"min": 6,  "max": 10},
    "Go":          {"min": 4,  "max": 7},
    "Rust":        {"min": 2,  "max": 5},
    "Java":        {"min": 2,  "max": 5},
    "Kotlin":      {"min": 0,  "max": 3},
}

TARGET_MIN = 30
TARGET_MAX = 50

# TypeScript and JavaScript count toward the same "JS ecosystem" bucket
JS_ECOSYSTEM = {"TypeScript", "JavaScript"}


def _lang_bucket(primary_lang: str) -> str:
    if primary_lang in JS_ECOSYSTEM:
        return "JS_ecosystem"
    return primary_lang


def select(input_path: str, out_path: str) -> None:
    with open(input_path) as f:
        data = json.load(f)

    repos = data["repos"]
    repos.sort(key=lambda r: r["composite_score"], reverse=True)

    bucket_counts: dict[str, int] = {}
    bucket_maxes: dict[str, int] = {
        "JS_ecosystem": LANGUAGE_QUOTAS["TypeScript"]["max"] + LANGUAGE_QUOTAS["JavaScript"]["max"],
        "Python": LANGUAGE_QUOTAS["Python"]["max"],
        "Go": LANGUAGE_QUOTAS["Go"]["max"],
        "Rust": LANGUAGE_QUOTAS["Rust"]["max"],
        "Java": LANGUAGE_QUOTAS["Java"]["max"],
        "Kotlin": LANGUAGE_QUOTAS["Kotlin"]["max"],
    }

    selected: list[dict] = []
    seen_orgs: dict[str, int] = {}

    for repo in repos:
        if len(selected) >= TARGET_MAX:
            break

        primary = repo["primary_language"]
        bucket = _lang_bucket(primary)

        if bucket_counts.get(bucket, 0) >= bucket_maxes.get(bucket, 3):
            continue

        org = repo["full_name"].split("/")[0]
        if seen_orgs.get(org, 0) >= 2:
            continue

        if not repo.get("has_test_dir", False):
            continue
        if not repo.get("has_ci", False):
            continue

        repo_entry = {
            **repo,
            "language_bucket": bucket,
            "selection_rank": len(selected) + 1,
        }
        selected.append(repo_entry)
        bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1
        seen_orgs[org] = seen_orgs.get(org, 0) + 1

    bucket_summary = {}
    for r in selected:
        b = r["language_bucket"]
        bucket_summary[b] = bucket_summary.get(b, 0) + 1

    bucket_mins = {
        "JS_ecosystem": LANGUAGE_QUOTAS["TypeScript"]["min"],
        "Python": LANGUAGE_QUOTAS["Python"]["min"],
        "Go": LANGUAGE_QUOTAS["Go"]["min"],
        "Rust": LANGUAGE_QUOTAS["Rust"]["min"],
        "Java": LANGUAGE_QUOTAS["Java"]["min"],
        "Kotlin": LANGUAGE_QUOTAS["Kotlin"]["min"],
    }
    for bucket_name, min_count in bucket_mins.items():
        actual = bucket_summary.get(bucket_name, 0)
        if actual < min_count:
            print(
                f"  [warn] {bucket_name}: only {actual} repos "
                f"selected (minimum {min_count})"
            )

    output = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": input_path,
        "total_selected": len(selected),
        "language_distribution": bucket_summary,
        "selection_criteria": {
            "target_range": [TARGET_MIN, TARGET_MAX],
            "language_quotas": LANGUAGE_QUOTAS,
            "max_per_org": 2,
            "require_tests": True,
            "require_ci": True,
        },
        "repos": selected,
    }

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(output, f, indent=2)

    print(f"\n  Selected {len(selected)} repos → {out_path}")
    print(f"  Distribution: {json.dumps(bucket_summary, indent=4)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Select repos with diversity constraints")
    parser.add_argument("--input", default="output/repos.json")
    parser.add_argument("--out", default="output/selected_repos.json")
    args = parser.parse_args()
    select(args.input, args.out)
