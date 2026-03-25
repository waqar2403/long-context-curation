#!/usr/bin/env python3
"""
Step 1 — Repository Discovery

Queries the GitHub Search API across multiple language categories,
scores each candidate on size, activity, language diversity, test
infrastructure, and extractable-task density, then writes a ranked
repos.json.

Usage:
    python discover_repos.py [--out output/repos.json]
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta

import github_client as gh

# ── search parameters ────────────────────────────────────────────────

LANGUAGES = ["TypeScript", "Python", "Go", "Rust", "Java", "Kotlin"]

MIN_STARS = 5000
PUSHED_AFTER = (datetime.now(timezone.utc) - timedelta(days=90)).strftime("%Y-%m-%d")

OSI_LICENSES = {
    "MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC",
    "MPL-2.0", "LGPL-2.1", "LGPL-3.0", "GPL-2.0", "GPL-3.0",
    "AGPL-3.0", "Unlicense", "0BSD",
}

TEST_DIR_NAMES = {"test", "tests", "__tests__", "spec", "testing", "e2e"}
CI_PATHS = {".github/workflows", ".circleci", "Jenkinsfile", ".travis.yml", ".gitlab-ci.yml"}

# ── helpers ──────────────────────────────────────────────────────────

def _normalize(value: float, lo: float, hi: float) -> float:
    if hi <= lo:
        return 0.0
    return max(0.0, min(1.0, (value - lo) / (hi - lo)))


def _has_directory(owner: str, repo: str, dir_name: str) -> bool:
    try:
        gh.get(f"/repos/{owner}/{repo}/contents/{dir_name}")
        return True
    except Exception:
        return False


def _check_test_dir(owner: str, repo: str) -> bool:
    for d in TEST_DIR_NAMES:
        if _has_directory(owner, repo, d):
            return True
    return False


def _check_ci(owner: str, repo: str) -> bool:
    for p in CI_PATHS:
        if _has_directory(owner, repo, p):
            return True
    return False


def _get_language_breakdown(owner: str, repo: str) -> dict[str, int]:
    try:
        data = gh.get(f"/repos/{owner}/{repo}/languages")
        if not data:
            return {}
        total = sum(data.values())
        if total == 0:
            return {}
        return {lang: round(bytes_ / total * 100) for lang, bytes_ in data.items()}
    except Exception:
        return {}


def _get_recent_commits(owner: str, repo: str) -> int:
    try:
        weeks = gh.get(f"/repos/{owner}/{repo}/stats/commit_activity")
        if not isinstance(weeks, list):
            return 0
        return sum(w.get("total", 0) for w in weeks[-12:])
    except Exception:
        return 0


def _get_closed_issues_with_prs(owner: str, repo: str) -> int:
    try:
        data = gh.get("/search/issues", params={
            "q": f"repo:{owner}/{repo} is:issue is:closed linked:pr",
            "per_page": 1,
        })
        return data.get("total_count", 0)
    except Exception:
        return 0


# ── scoring ──────────────────────────────────────────────────────────

WEIGHT_STARS       = 0.10
WEIGHT_SIZE        = 0.15
WEIGHT_LANGS       = 0.15
WEIGHT_COMMITS     = 0.15
WEIGHT_TESTS       = 0.20
WEIGHT_CI          = 0.10
WEIGHT_ISSUES      = 0.15


def score_repo(repo_data: dict, extras: dict) -> float:
    return (
        _normalize(repo_data["stargazers_count"], MIN_STARS, 100_000) * WEIGHT_STARS
        + _normalize(repo_data["size"], 50_000, 5_000_000) * WEIGHT_SIZE
        + _normalize(extras["language_count"], 2, 10) * WEIGHT_LANGS
        + _normalize(extras["recent_commits"], 50, 500) * WEIGHT_COMMITS
        + (1.0 if extras["has_tests"] else 0.0) * WEIGHT_TESTS
        + (1.0 if extras["has_ci"] else 0.0) * WEIGHT_CI
        + _normalize(extras["closed_issues_with_prs"], 50, 1000) * WEIGHT_ISSUES
    )


# ── main ─────────────────────────────────────────────────────────────

def discover(out_path: str) -> None:
    seen: set[str] = set()
    candidates: list[dict] = []

    for lang in LANGUAGES:
        query = f"language:{lang} stars:>{MIN_STARS} pushed:>{PUSHED_AFTER}"
        print(f"\n{'='*60}")
        print(f"  Searching: {lang}  (query: {query})")
        print(f"{'='*60}")

        try:
            results = gh.get("/search/repositories", params={
                "q": query,
                "sort": "stars",
                "order": "desc",
                "per_page": 40,
            })
            items = results.get("items", []) if isinstance(results, dict) else []
        except Exception as exc:
            print(f"  [error] search failed for {lang}: {exc}")
            continue

        print(f"  Got {len(items)} results")

        for repo in items:
            full_name = repo["full_name"]
            if full_name in seen:
                continue
            seen.add(full_name)

            license_info = repo.get("license") or {}
            spdx = license_info.get("spdx_id", "NOASSERTION")
            if spdx not in OSI_LICENSES:
                print(f"  [skip] {full_name}: license {spdx}")
                continue

            if repo.get("fork", False):
                continue

            if repo.get("archived", False):
                continue

            owner, name = full_name.split("/")
            print(f"  Scoring {full_name} …", end=" ", flush=True)

            langs = _get_language_breakdown(owner, name)
            recent_commits = _get_recent_commits(owner, name)
            has_tests = _check_test_dir(owner, name)
            has_ci = _check_ci(owner, name)
            closed_issues = _get_closed_issues_with_prs(owner, name)

            extras = {
                "language_count": len(langs),
                "languages": langs,
                "recent_commits": recent_commits,
                "has_tests": has_tests,
                "has_ci": has_ci,
                "closed_issues_with_prs": closed_issues,
            }

            composite = score_repo(repo, extras)
            print(f"score={composite:.3f}")

            candidates.append({
                "full_name": full_name,
                "url": repo["html_url"],
                "description": (repo.get("description") or "")[:200],
                "stars": repo["stargazers_count"],
                "size_kb": repo["size"],
                "primary_language": repo.get("language") or lang,
                "language_count": len(langs),
                "languages": langs,
                "recent_commits_12w": recent_commits,
                "has_test_dir": has_tests,
                "has_ci": has_ci,
                "license": spdx,
                "closed_issues_with_prs": closed_issues,
                "last_pushed": repo.get("pushed_at", ""),
                "topics": repo.get("topics", []),
                "composite_score": round(composite, 4),
            })

            time.sleep(0.3)

    candidates.sort(key=lambda r: r["composite_score"], reverse=True)

    output = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_candidates": len(candidates),
        "search_criteria": {
            "min_stars": MIN_STARS,
            "pushed_after": PUSHED_AFTER,
            "languages_searched": LANGUAGES,
            "allowed_licenses": sorted(OSI_LICENSES),
        },
        "repos": candidates,
    }

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(output, f, indent=2)

    print(f"\n  Wrote {len(candidates)} candidates → {out_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Discover candidate repositories")
    parser.add_argument("--out", default="output/repos.json")
    args = parser.parse_args()
    discover(args.out)
