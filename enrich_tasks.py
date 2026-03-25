#!/usr/bin/env python3
"""
Step 4 — Task Enrichment

Takes raw task manifests from extract_tasks.py and adds:
  - environment details (runtime, package manager, install/build commands)
  - validation block (test_command, fail_to_pass, pass_to_pass placeholders)
  - context metadata (required_files, dependency_chain, token estimates)
  - reasoning_type classification
  - downloads the gold patch file

Usage:
    python enrich_tasks.py [--input-dir output/raw_tasks]
                           [--out-dir output/enriched_tasks]
"""

import argparse
import json
import os
import subprocess
import shutil
import tempfile
from datetime import datetime, timezone

import github_client as gh

# ── environment detection ────────────────────────────────────────────

RUNTIME_INDICATORS = {
    "package.json":     {"runtime": "node",   "pkg_mgr": "npm"},
    "pnpm-lock.yaml":   {"runtime": "node",   "pkg_mgr": "pnpm"},
    "yarn.lock":        {"runtime": "node",   "pkg_mgr": "yarn"},
    "requirements.txt": {"runtime": "python", "pkg_mgr": "pip"},
    "pyproject.toml":   {"runtime": "python", "pkg_mgr": "pip"},
    "Pipfile":          {"runtime": "python", "pkg_mgr": "pipenv"},
    "setup.py":         {"runtime": "python", "pkg_mgr": "pip"},
    "go.mod":           {"runtime": "go",     "pkg_mgr": "go"},
    "Cargo.toml":       {"runtime": "rust",   "pkg_mgr": "cargo"},
    "pom.xml":          {"runtime": "java",   "pkg_mgr": "maven"},
    "build.gradle":     {"runtime": "java",   "pkg_mgr": "gradle"},
    "build.gradle.kts": {"runtime": "java",   "pkg_mgr": "gradle"},
}

INSTALL_COMMANDS = {
    "npm":    "npm ci",
    "pnpm":   "pnpm install --frozen-lockfile",
    "yarn":   "yarn install --frozen-lockfile",
    "pip":    "pip install -r requirements.txt",
    "pipenv": "pipenv install --dev",
    "go":     "go mod download",
    "cargo":  "cargo fetch",
    "maven":  "mvn dependency:resolve",
    "gradle": "./gradlew dependencies",
}

TEST_COMMANDS = {
    "npm":    "npm test",
    "pnpm":   "pnpm test",
    "yarn":   "yarn test",
    "pip":    "python -m pytest",
    "pipenv": "pipenv run pytest",
    "go":     "go test ./...",
    "cargo":  "cargo test",
    "maven":  "mvn test",
    "gradle": "./gradlew test",
}

RUNTIME_VERSIONS = {
    "node":   "20",
    "python": "3.11",
    "go":     "1.22",
    "rust":   "1.77",
    "java":   "21",
}


def _detect_environment(owner: str, repo: str) -> dict:
    """Check repo root for dependency/build files to infer environment."""
    try:
        contents = gh.get(f"/repos/{owner}/{repo}/contents/")
    except Exception:
        return _default_env()

    filenames = {item["name"] for item in contents if item["type"] == "file"}

    for indicator, info in RUNTIME_INDICATORS.items():
        if indicator in filenames:
            rt = info["runtime"]
            pm = info["pkg_mgr"]
            return {
                "runtime": rt,
                "runtime_version": RUNTIME_VERSIONS.get(rt, ""),
                "package_manager": pm,
                "install_command": INSTALL_COMMANDS.get(pm, ""),
                "build_command": "",
                "setup_commands": [],
                "env_vars": {},
                "docker_image": None,
                "timeout_seconds": 1200,
            }

    return _default_env()


def _default_env() -> dict:
    return {
        "runtime": "unknown",
        "runtime_version": "",
        "package_manager": "unknown",
        "install_command": "",
        "build_command": "",
        "setup_commands": [],
        "env_vars": {},
        "docker_image": None,
        "timeout_seconds": 1200,
    }


# ── reasoning type inference ─────────────────────────────────────────

def _infer_reasoning_types(affected_files: list[str],
                           affected_dirs: list[str]) -> list[str]:
    types = []

    top_level_dirs = set()
    for d in affected_dirs:
        parts = d.split("/")
        if parts:
            top_level_dirs.add(parts[0])
    if len(top_level_dirs) >= 2:
        types.append("cross-module")

    config_exts = {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf"}
    has_config = any(os.path.splitext(f)[1] in config_exts for f in affected_files)
    has_source = any(os.path.splitext(f)[1] in {".ts", ".py", ".go", ".rs", ".java", ".js"}
                     for f in affected_files)
    if has_config and has_source:
        types.append("config-propagation")

    api_indicators = ["api/", "routes/", "handlers/", "controllers/",
                      "endpoints/", "server/", "client/"]
    if any(ind in f.lower() for f in affected_files for ind in api_indicators):
        types.append("api-boundary")

    type_indicators = ["types/", "interfaces/", "models/", "schema"]
    if any(ind in f.lower() for f in affected_files for ind in type_indicators):
        types.append("type-system")

    if any("middleware" in f.lower() or "pipe" in f.lower() or "chain" in f.lower()
           for f in affected_files):
        types.append("data-flow-tracing")

    error_indicators = ["error", "exception", "fault", "retry", "fallback"]
    if any(ind in f.lower() for f in affected_files for ind in error_indicators):
        types.append("error-handling-chain")

    return types if types else ["cross-module"]


# ── token estimation ─────────────────────────────────────────────────

AVG_TOKENS_PER_LOC = 4

def _estimate_context_tokens(affected_files: list[str],
                              repo_size_kb: int) -> int:
    estimated_loc = len(affected_files) * 200
    extra_context_files = max(len(affected_files) * 2, 10)
    total_loc = estimated_loc + (extra_context_files * 150)
    return total_loc * AVG_TOKENS_PER_LOC


# ── gold patch download ─────────────────────────────────────────────

def _download_gold_patch(owner: str, repo: str, pr_number: int,
                         dest_path: str) -> bool:
    url = f"https://github.com/{owner}/{repo}/pull/{pr_number}.patch"
    try:
        import requests
        resp = requests.get(url, timeout=30, headers={
            "Authorization": f"token {os.environ.get('GITHUB_TOKEN', '')}",
        })
        if resp.status_code == 200:
            with open(dest_path, "w") as f:
                f.write(resp.text)
            return True
    except Exception as exc:
        print(f"    [warn] failed to download patch: {exc}")
    return False


# ── main enrichment ──────────────────────────────────────────────────

def enrich_task(task: dict) -> dict:
    owner, repo = task["repo"]["full_name"].split("/")
    enriched = json.loads(json.dumps(task))

    env = _detect_environment(owner, repo)
    enriched["environment"] = env

    affected = task["gold_patch"]["affected_files"]
    test_files = task["gold_patch"].get("test_files_changed", [])
    source_files = task["gold_patch"].get("source_files_changed", [])

    enriched["validation"] = {
        "test_command": TEST_COMMANDS.get(env["package_manager"], ""),
        "fail_to_pass": test_files,
        "pass_to_pass": [],
    }

    reasoning = _infer_reasoning_types(
        affected, task["gold_patch"]["affected_directories"]
    )
    enriched["classification"]["reasoning_types"] = reasoning

    repo_size = task["repo"].get("size_kb", 100000)
    required_files = list(affected)
    enriched["context"] = {
        "required_files": required_files,
        "dependency_chain": source_files,
        "min_context_tokens": _estimate_context_tokens(affected, repo_size),
        "total_repo_files": 0,
        "total_repo_loc": 0,
    }

    enriched["difficulty_signals"]["dependency_depth"] = len(source_files)
    enriched["difficulty_signals"]["requires_test_understanding"] = len(test_files) > 0
    enriched["difficulty_signals"]["requires_config_understanding"] = (
        "config-propagation" in reasoning
    )
    enriched["difficulty_signals"]["estimated_human_hours"] = round(
        0.5 * task["gold_patch"]["files_changed"]
        + 0.1 * task["gold_patch"]["insertions"]
        + 0.1 * task["gold_patch"]["deletions"],
        1,
    )

    return enriched


def enrich_all(input_dir: str, out_dir: str) -> None:
    index_path = os.path.join(input_dir, "index.json")
    if not os.path.exists(index_path):
        print(f"  [error] No index.json in {input_dir}")
        return

    with open(index_path) as f:
        index = json.load(f)

    os.makedirs(out_dir, exist_ok=True)
    enriched_tasks: list[dict] = []

    for entry in index["tasks"]:
        iid = entry["instance_id"]
        manifest_path = os.path.join(input_dir, iid, "manifest.json")
        if not os.path.exists(manifest_path):
            print(f"  [skip] {iid}: manifest not found")
            continue

        with open(manifest_path) as f:
            task = json.load(f)

        print(f"  Enriching {iid} …", end=" ", flush=True)
        enriched = enrich_task(task)

        task_out_dir = os.path.join(out_dir, iid)
        os.makedirs(task_out_dir, exist_ok=True)

        owner, repo = task["repo"]["full_name"].split("/")
        pr_num = task["provenance"]["pr_number"]
        patch_path = os.path.join(task_out_dir, "gold.patch")
        patch_ok = _download_gold_patch(owner, repo, pr_num, patch_path)
        print(f"patch={'ok' if patch_ok else 'FAILED'}")

        with open(os.path.join(task_out_dir, "manifest.json"), "w") as f:
            json.dump(enriched, f, indent=2)

        enriched_tasks.append(enriched)

    new_index = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": input_dir,
        "total_tasks": len(enriched_tasks),
        "difficulty_distribution": {},
        "language_distribution": {},
        "task_type_distribution": {},
        "tasks": [],
    }

    for t in enriched_tasks:
        diff = t["classification"]["difficulty_tier"]
        new_index["difficulty_distribution"][diff] = (
            new_index["difficulty_distribution"].get(diff, 0) + 1
        )
        lang = t["repo"].get("primary_language", "Unknown")
        new_index["language_distribution"][lang] = (
            new_index["language_distribution"].get(lang, 0) + 1
        )
        tt = t["classification"]["task_type"]
        new_index["task_type_distribution"][tt] = (
            new_index["task_type_distribution"].get(tt, 0) + 1
        )
        new_index["tasks"].append({
            "instance_id": t["instance_id"],
            "repo": t["repo"]["full_name"],
            "task_type": tt,
            "difficulty": diff,
            "reasoning_types": t["classification"]["reasoning_types"],
            "files_changed": t["gold_patch"]["files_changed"],
            "languages": t["repo"].get("languages", []),
            "has_patch": os.path.exists(
                os.path.join(out_dir, t["instance_id"], "gold.patch")
            ),
        })

    with open(os.path.join(out_dir, "index.json"), "w") as f:
        json.dump(new_index, f, indent=2)

    print(f"\n  Enriched {len(enriched_tasks)} tasks → {out_dir}/")
    print(f"  Difficulty: {json.dumps(new_index['difficulty_distribution'])}")
    print(f"  Languages:  {json.dumps(new_index['language_distribution'])}")
    print(f"  Types:      {json.dumps(new_index['task_type_distribution'])}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Enrich raw tasks with metadata")
    parser.add_argument("--input-dir", default="output/raw_tasks")
    parser.add_argument("--out-dir", default="output/enriched_tasks")
    args = parser.parse_args()
    enrich_all(args.input_dir, args.out_dir)
