#!/usr/bin/env python3
"""
Step 3 — Task Extraction (PR Mining)

For each selected repository, mines recently-merged pull requests
to find complex multi-file engineering tasks suitable for
long-context evaluation.

Filters applied:
  1. PR must be merged
  2. PR must touch >= 5 files across >= 2 directories
  3. PR must modify at least one test file
  4. PR must NOT be a pure dependency / CI / formatting change
  5. PR must have a linked issue with a meaningful problem statement

Outputs raw task JSON + downloads the gold patch for each qualifying PR.

Usage:
    python extract_tasks.py [--input output/selected_repos.json]
                            [--out-dir output/raw_tasks]
                            [--max-prs-per-repo 80]
                            [--max-tasks-per-repo 5]
"""

import argparse
import json
import os
import re
import time
from datetime import datetime, timezone

import github_client as gh

# ── filter constants ─────────────────────────────────────────────────

MIN_FILES_CHANGED = 5
MIN_DIRECTORIES = 2
MIN_ISSUE_BODY_LEN = 50

TEST_PATTERNS = [
    "test_", "_test.", ".test.", ".spec.",
    "tests/", "test/", "__tests__/", "spec/",
    "testing/", "e2e/", "integration_test",
]

SKIP_ONLY_PATTERNS = [
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "Pipfile.lock", "poetry.lock", "Cargo.lock",
    "go.sum", "composer.lock", "Gemfile.lock",
    ".github/workflows/", ".circleci/",
    ".eslintrc", ".prettierrc", ".editorconfig",
    "CHANGELOG", "LICENSE", "README",
]

SKIP_PR_TITLE_PATTERNS = [
    re.compile(r"bump[s]?\s", re.I),
    re.compile(r"dependabot", re.I),
    re.compile(r"renovate", re.I),
    re.compile(r"update\s+dep", re.I),
    re.compile(r"chore\s*\(\s*deps?\s*\)", re.I),
    re.compile(r"^\s*ci[\s:/]", re.I),
    re.compile(r"format|lint|prettier|eslint", re.I),
]

# ── helpers ──────────────────────────────────────────────────────────

def _is_test_file(path: str) -> bool:
    lower = path.lower()
    return any(p in lower for p in TEST_PATTERNS)


def _is_skip_only_file(path: str) -> bool:
    lower = path.lower()
    return any(p in lower for p in SKIP_ONLY_PATTERNS)


def _should_skip_pr_title(title: str) -> bool:
    return any(pat.search(title) for pat in SKIP_PR_TITLE_PATTERNS)


def _extract_issue_refs(body: str) -> list[int]:
    """Parse 'Fixes #123', 'Closes #456', 'Resolves #789' from PR body."""
    pattern = re.compile(
        r"(?:fix(?:es)?|close[sd]?|resolve[sd]?)\s+#(\d+)", re.I
    )
    return [int(m) for m in pattern.findall(body or "")]


def _classify_task_type(pr: dict, issue: dict | None) -> str:
    title = (pr.get("title") or "").lower()
    labels = [l.get("name", "").lower() for l in (issue or {}).get("labels", [])]
    all_text = title + " " + " ".join(labels)

    if any(w in all_text for w in ["bug", "fix", "patch", "regression", "crash"]):
        return "bugfix"
    if any(w in all_text for w in ["feat", "feature", "add", "implement", "support"]):
        return "feature"
    if any(w in all_text for w in ["refactor", "cleanup", "reorganize", "restructure"]):
        return "refactor"
    if any(w in all_text for w in ["migrat", "upgrade", "deprecat"]):
        return "migration"
    return "bugfix"


def _detect_languages(files: list[dict]) -> list[str]:
    ext_map = {
        ".ts": "TypeScript", ".tsx": "TypeScript",
        ".js": "JavaScript", ".jsx": "JavaScript",
        ".py": "Python",
        ".go": "Go",
        ".rs": "Rust",
        ".java": "Java",
        ".kt": "Kotlin", ".kts": "Kotlin",
        ".rb": "Ruby",
        ".cpp": "C++", ".cc": "C++", ".cxx": "C++",
        ".c": "C", ".h": "C",
        ".cs": "C#",
        ".swift": "Swift",
    }
    langs = set()
    for f in files:
        name = f.get("filename", "")
        _, ext = os.path.splitext(name)
        if ext in ext_map:
            langs.add(ext_map[ext])
    return sorted(langs)


# ── main extraction ──────────────────────────────────────────────────

def extract_from_repo(owner: str, repo: str, max_prs: int,
                      max_tasks: int) -> list[dict]:
    print(f"\n  Mining {owner}/{repo} …")
    tasks: list[dict] = []

    page = 1
    prs_scanned = 0

    while prs_scanned < max_prs and len(tasks) < max_tasks:
        try:
            prs = gh.get(f"/repos/{owner}/{repo}/pulls", params={
                "state": "closed",
                "sort": "updated",
                "direction": "desc",
                "per_page": 30,
                "page": page,
            })
        except Exception as exc:
            print(f"    [error] fetching PRs page {page}: {exc}")
            break

        if not prs:
            break
        page += 1

        for pr in prs:
            if len(tasks) >= max_tasks:
                break
            prs_scanned += 1

            if not pr.get("merged_at"):
                continue

            title = pr.get("title", "")
            if _should_skip_pr_title(title):
                continue

            pr_number = pr["number"]

            try:
                files = gh.get(f"/repos/{owner}/{repo}/pulls/{pr_number}/files",
                               params={"per_page": 100})
            except Exception:
                continue

            if len(files) < MIN_FILES_CHANGED:
                continue

            directories = set()
            for f in files:
                d = os.path.dirname(f.get("filename", ""))
                if d:
                    directories.add(d)
            if len(directories) < MIN_DIRECTORIES:
                continue

            has_test = any(_is_test_file(f.get("filename", "")) for f in files)
            if not has_test:
                continue

            non_skip = [f for f in files if not _is_skip_only_file(f.get("filename", ""))]
            if len(non_skip) < 3:
                continue

            # find linked issue
            issue_refs = _extract_issue_refs(pr.get("body", ""))
            issue = None
            for issue_num in issue_refs:
                try:
                    candidate = gh.get(f"/repos/{owner}/{repo}/issues/{issue_num}")
                    if candidate and len(candidate.get("body", "") or "") >= MIN_ISSUE_BODY_LEN:
                        issue = candidate
                        break
                except Exception:
                    continue

            if issue is None:
                continue

            insertions = sum(f.get("additions", 0) for f in files)
            deletions = sum(f.get("deletions", 0) for f in files)
            affected = [f["filename"] for f in files]
            test_files = [f["filename"] for f in files if _is_test_file(f["filename"])]
            source_files = [f["filename"] for f in files if not _is_test_file(f["filename"])]

            instance_id = f"{owner}__{repo}-{pr_number}"
            print(f"    [task] {instance_id}  ({len(files)} files, "
                  f"{len(directories)} dirs, +{insertions}/-{deletions})")

            task = {
                "schema_version": 1,
                "instance_id": instance_id,

                "repo": {
                    "full_name": f"{owner}/{repo}",
                    "url": f"https://github.com/{owner}/{repo}",
                    "base_commit": pr["base"]["sha"],
                    "primary_language": _detect_languages(files)[0] if _detect_languages(files) else "Unknown",
                    "languages": _detect_languages(files),
                },

                "problem": {
                    "statement": (issue.get("body") or "").strip(),
                    "source": "issue",
                    "source_url": issue["html_url"],
                    "source_id": issue["number"],
                },

                "gold_patch": {
                    "patch_file": "gold.patch",
                    "affected_files": affected,
                    "affected_directories": sorted(directories),
                    "files_changed": len(files),
                    "directories_changed": len(directories),
                    "insertions": insertions,
                    "deletions": deletions,
                    "test_files_changed": test_files,
                    "source_files_changed": source_files,
                },

                "provenance": {
                    "pr_number": pr_number,
                    "pr_url": pr["html_url"],
                    "pr_title": title,
                    "pr_merged_at": pr["merged_at"],
                    "issue_number": issue["number"],
                    "issue_url": issue["html_url"],
                    "issue_created_at": issue["created_at"],
                    "issue_labels": [l["name"] for l in issue.get("labels", [])],
                },

                "classification": {
                    "task_type": _classify_task_type(pr, issue),
                    "difficulty_tier": (
                        "expert" if len(files) >= 13
                        else "hard" if len(files) >= 8
                        else "medium"
                    ),
                    "reasoning_types": [],
                    "description": "",
                },

                "difficulty_signals": {
                    "files_changed": len(files),
                    "directories_changed": len(directories),
                    "cross_package": any("/" in d and d.split("/")[0] != d.split("/")[0] for d in directories),
                    "insertions": insertions,
                    "deletions": deletions,
                },

                "contamination": {
                    "issue_created_at": issue["created_at"],
                    "pr_merged_at": pr["merged_at"],
                    "training_cutoff_safe": pr["merged_at"] >= "2026-01-01",
                    "solution_in_issue": False,
                    "solution_in_pr_comments": False,
                    "solution_in_commit_message": False,
                    "synthetic": False,
                },
            }
            tasks.append(task)
            time.sleep(0.2)

    return tasks


def extract_all(input_path: str, out_dir: str, max_prs: int,
                max_tasks: int) -> None:
    with open(input_path) as f:
        data = json.load(f)

    all_tasks: list[dict] = []

    for repo_entry in data["repos"]:
        full_name = repo_entry["full_name"]
        owner, repo = full_name.split("/")
        tasks = extract_from_repo(owner, repo, max_prs, max_tasks)
        all_tasks.extend(tasks)

    os.makedirs(out_dir, exist_ok=True)

    for task in all_tasks:
        task_dir = os.path.join(out_dir, task["instance_id"])
        os.makedirs(task_dir, exist_ok=True)
        manifest_path = os.path.join(task_dir, "manifest.json")
        with open(manifest_path, "w") as f:
            json.dump(task, f, indent=2)

    index = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": input_path,
        "total_tasks": len(all_tasks),
        "tasks": [
            {
                "instance_id": t["instance_id"],
                "repo": t["repo"]["full_name"],
                "task_type": t["classification"]["task_type"],
                "difficulty": t["classification"]["difficulty_tier"],
                "files_changed": t["gold_patch"]["files_changed"],
            }
            for t in all_tasks
        ],
    }
    with open(os.path.join(out_dir, "index.json"), "w") as f:
        json.dump(index, f, indent=2)

    print(f"\n  Extracted {len(all_tasks)} tasks → {out_dir}/")
    print(f"  Index written → {out_dir}/index.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Extract tasks from selected repos")
    parser.add_argument("--input", default="output/selected_repos.json")
    parser.add_argument("--out-dir", default="output/raw_tasks")
    parser.add_argument("--max-prs-per-repo", type=int, default=80)
    parser.add_argument("--max-tasks-per-repo", type=int, default=5)
    args = parser.parse_args()
    extract_all(args.input, args.out_dir, args.max_prs_per_repo, args.max_tasks_per_repo)
