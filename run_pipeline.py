#!/usr/bin/env python3
"""
Long-Context & Complex Reasoning — Task Curation Pipeline
==========================================================

End-to-end pipeline that:
  1. Discovers candidate repositories via GitHub Search API
  2. Selects 30-50 diverse repos with language & org quotas
  3. Extracts complex multi-file tasks from merged PRs
  4. Enriches tasks with environment, validation, and context metadata
  5. Validates every task against the manifest schema
  6. Exports the final dataset ready for Gemini CLI evaluation

Usage:
    export GITHUB_TOKEN="ghp_..."
    python run_pipeline.py [--output-root output] [--skip-discovery]

Flags:
    --output-root DIR       Base directory for all outputs (default: output)
    --skip-discovery        Re-use existing repos.json (saves API calls)
    --skip-selection        Re-use existing selected_repos.json
    --skip-extraction       Re-use existing raw_tasks/
    --skip-enrichment       Re-use existing enriched_tasks/
    --max-prs-per-repo N    Max PRs to scan per repo (default: 80)
    --max-tasks-per-repo N  Max tasks to extract per repo (default: 5)
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

def _banner(step: int, title: str) -> None:
    width = 64
    print(f"\n{'#'*width}")
    print(f"#  STEP {step}: {title}")
    print(f"#  {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
    print(f"{'#'*width}\n")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Long-Context Task Curation Pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--output-root", default="output")
    parser.add_argument("--skip-discovery", action="store_true")
    parser.add_argument("--skip-selection", action="store_true")
    parser.add_argument("--skip-extraction", action="store_true")
    parser.add_argument("--skip-enrichment", action="store_true")
    parser.add_argument("--max-prs-per-repo", type=int, default=80)
    parser.add_argument("--max-tasks-per-repo", type=int, default=5)
    args = parser.parse_args()

    root = args.output_root
    repos_path = os.path.join(root, "repos.json")
    selected_path = os.path.join(root, "selected_repos.json")
    raw_dir = os.path.join(root, "raw_tasks")
    enriched_dir = os.path.join(root, "enriched_tasks")
    validated_dir = os.path.join(root, "validated_tasks")

    os.makedirs(root, exist_ok=True)

    start = time.time()

    # ── Step 1: Discover ─────────────────────────────────────────────
    if not args.skip_discovery:
        _banner(1, "REPOSITORY DISCOVERY")
        from discover_repos import discover
        discover(repos_path)
    else:
        print(f"\n  [skip] Step 1: using existing {repos_path}")

    if not os.path.exists(repos_path):
        sys.exit(f"  [fatal] {repos_path} not found. Run without --skip-discovery.")

    # ── Step 2: Select ───────────────────────────────────────────────
    if not args.skip_selection:
        _banner(2, "REPOSITORY SELECTION")
        from select_repos import select
        select(repos_path, selected_path)
    else:
        print(f"\n  [skip] Step 2: using existing {selected_path}")

    if not os.path.exists(selected_path):
        sys.exit(f"  [fatal] {selected_path} not found. Run without --skip-selection.")

    # ── Step 3: Extract ──────────────────────────────────────────────
    if not args.skip_extraction:
        _banner(3, "TASK EXTRACTION (PR MINING)")
        from extract_tasks import extract_all
        extract_all(selected_path, raw_dir,
                     args.max_prs_per_repo, args.max_tasks_per_repo)
    else:
        print(f"\n  [skip] Step 3: using existing {raw_dir}/")

    if not os.path.exists(os.path.join(raw_dir, "index.json")):
        sys.exit(f"  [fatal] {raw_dir}/index.json not found. Run without --skip-extraction.")

    # ── Step 4: Enrich ───────────────────────────────────────────────
    if not args.skip_enrichment:
        _banner(4, "TASK ENRICHMENT")
        from enrich_tasks import enrich_all
        enrich_all(raw_dir, enriched_dir)
    else:
        print(f"\n  [skip] Step 4: using existing {enriched_dir}/")

    if not os.path.exists(os.path.join(enriched_dir, "index.json")):
        sys.exit(
            f"  [fatal] {enriched_dir}/index.json not found. "
            "Run without --skip-enrichment."
        )

    # ── Step 5: Validate & Export ────────────────────────────────────
    _banner(5, "VALIDATION & EXPORT")
    from validate_tasks import validate_all
    validate_all(enriched_dir, validated_dir)

    # ── Summary ──────────────────────────────────────────────────────
    elapsed = time.time() - start
    final_index_path = os.path.join(validated_dir, "index.json")
    if os.path.exists(final_index_path):
        with open(final_index_path) as f:
            final = json.load(f)

        print(f"\n{'='*64}")
        print(f"  PIPELINE COMPLETE")
        print(f"{'='*64}")
        print(f"  Total time:      {elapsed:.1f}s")
        print(f"  Final tasks:     {final['total_passed']}")
        print(f"  Difficulty:      {json.dumps(final['difficulty_distribution'])}")
        print(f"  Languages:       {json.dumps(final['language_distribution'])}")
        print(f"  Task types:      {json.dumps(final['task_type_distribution'])}")
        print(f"  Reasoning types: {json.dumps(final.get('reasoning_type_distribution', {}))}")
        print(f"\n  Output directory: {validated_dir}/")
        print(f"  Each task folder contains:")
        print(f"    manifest.json  — full SWE-bench-compatible task specification")
        print(f"    gold.patch     — reference solution diff")
        print(f"\n  Ready for Gemini CLI evaluation integration.")
    else:
        print(f"\n  [warn] No final index found — check validation errors above.")


if __name__ == "__main__":
    main()
