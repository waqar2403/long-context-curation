# Long-Context & Complex Reasoning — Task Curation Pipeline

Automated pipeline for curating a high-quality evaluation dataset of complex,
multi-file engineering tasks from large open-source repositories. Designed for
the **Gemini CLI** long-context evaluation framework.

## Architecture

```
┌─────────────┐     ┌─────────────┐     ┌─────────────┐     ┌─────────────┐     ┌─────────────┐
│  Discover    │────▶│   Select    │────▶│   Extract   │────▶│   Enrich    │────▶│  Validate   │
│  repos.json  │     │ selected.json│    │ raw_tasks/  │     │ enriched/   │     │ validated/  │
└─────────────┘     └─────────────┘     └─────────────┘     └─────────────┘     └─────────────┘
 GitHub Search        Language quotas     PR mining &          Environment,        Schema checks,
 API scoring          Org diversity       multi-file filter    validation,         quality gate,
                                                               context metadata    final export
```

## Quick Start

```bash
# 1. Install
pip install -r requirements.txt

# 2. Set GitHub token
export GITHUB_TOKEN="ghp_..."

# 3. Run full pipeline
python run_pipeline.py

# 4. Results in output/validated_tasks/
```

## Pipeline Steps

| Step | Script | Input | Output | Description |
|------|--------|-------|--------|-------------|
| 1 | `discover_repos.py` | GitHub API | `repos.json` | Search 6 languages, score on size/activity/tests/CI |
| 2 | `select_repos.py` | `repos.json` | `selected_repos.json` | Apply diversity quotas (30-50 repos, max 2/org) |
| 3 | `extract_tasks.py` | `selected_repos.json` | `raw_tasks/` | Mine PRs: ≥5 files, ≥2 dirs, linked issue, tests |
| 4 | `enrich_tasks.py` | `raw_tasks/` | `enriched_tasks/` | Add env detection, validation, context, reasoning |
| 5 | `validate_tasks.py` | `enriched_tasks/` | `validated_tasks/` | 10-point schema validation, export passing tasks |

## Output Format

Each validated task produces a folder with:
- `manifest.json` — SWE-bench-compatible task specification
- `gold.patch` — Reference solution diff

The manifest follows the schema defined in our approach document, with fields
for repo metadata, problem statement, provenance, environment, validation
(fail_to_pass / pass_to_pass), context, classification, contamination control,
and difficulty signals.

## Incremental Runs

```bash
# Skip expensive discovery if repos.json exists
python run_pipeline.py --skip-discovery

# Skip everything up to validation
python run_pipeline.py --skip-discovery --skip-selection --skip-extraction --skip-enrichment
```

## Configuration

Key constants are defined at the top of each script:

- **discover_repos.py**: `LANGUAGES`, `MIN_STARS`, `PUSHED_AFTER`, scoring weights
- **select_repos.py**: `LANGUAGE_QUOTAS`, `TARGET_MIN`/`TARGET_MAX`, max per org
- **extract_tasks.py**: `MIN_FILES_CHANGED`, `MIN_DIRECTORIES`, skip patterns
- **enrich_tasks.py**: Runtime detection, test command inference, token estimation
- **validate_tasks.py**: 10 validation rules (V1-V10)
