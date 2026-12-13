# Are the Campaigns Working? — Solution Guide

> **Challenge:** HackerRank Orchestrate · December 2026  
> **Task:** Build an evidence-grounded AI marketing-budget agent and end-to-end evaluator across 30 client campaigns and 500 scored budget-review requests.

---

## 1. Problem Overview

At budget review time, a marketing agency must decide where each client's remaining budget should go across **30 client campaigns** (`dataset/campaign_briefs/*.md`) and **500 scored requests** (`dataset/marketing_requests.csv`, plus 37 worked samples in `dataset/sample_marketing_requests.csv` and `dataset/sample_output.csv`).

Each request specifies `case_id`, `campaign_id`, `question`, `as_of` (strict evidence cutoff date), `decision_deadline`, `budget_usd`, `objective` (`cost_per_outcome`, `net_value`, or `max_confirmed_outcomes`), `success_event`, and a `secondary_metric` guardrail (`secondary_operator` and `secondary_limit_pct`, e.g., `seven_day_uninstall_rate <= 10%`).

Producing a valid plan requires joining and reasoning across **8 SQLite databases**, **30 Markdown campaign briefs**, and **88 creative media assets** (`60 .jpg` images and `28 .mp4` videos):

| Data Source | Role in Decision |
| :--- | :--- |
| `dataset/campaign_briefs/*.md` | Client goal, qualifying outcome rules, audience, budget, and deadlines |
| `dataset/case_scopes.sqlite` (`case_scopes`) | Candidate placements (`scope_id`), markets/audiences/devices/languages, `eligible` flag, and `max_spend_usd` caps |
| `dataset/ad_limits.sqlite` (`ad_limits`) | Ad-specific spend/capacity caps effective by `as_of` |
| `dataset/ads.sqlite` (`ads`) & `dataset/media/` | Client (`campaign`) and peer/competitor (`peer`) ad copy, CTA, brand, and `.jpg`/`.mp4` paths |
| `dataset/delivery_report.sqlite` (`delivery_report`) | Historical impressions, clicks, interactions, video starts, and `spend_usd` by `delivery_id` and `delivery_date` |
| `dataset/outcome_reports.sqlite` (`outcome_reports`) | Funnel counts, qualifying outcomes, `reported_on`, `settles_on`, and `measurement_definition` |
| `dataset/secondary_reports.sqlite` (`secondary_reports`) | Secondary metric `numerator`, `denominator`, `window_days`, `reported_on`, and `settles_on` |
| `dataset/ab_tests.sqlite` (`ab_tests`) | Completed A/B test arms, `delivery_id` mappings, `changed_element`, `held_fixed`, and `reported_on` |
| `dataset/video_segment_metrics.sqlite` (`video_segment_metrics`) | Video playback retention and CTA clicks by timestamp (`segment_start_ms`–`segment_end_ms`) |

### Core Constraints
1. **Strict `as_of` Evidence Cutoff:** Records with `reported_on > as_of`, `delivery_date > as_of`, or `effective_on > as_of` are excluded. Metrics with `settles_on > as_of` are treated as `pending` (`null` numeric value and `meets_limit: null` — never `0`).
2. **Primary Objective vs. Secondary Guardrail:** Variants that breach `secondary_limit_pct` or lack settled guardrail evidence cannot be funded.
3. **Unallocated Budget Discipline:** Unsupported spend (when eligible scopes cap out, results are pending, or variants fail guardrails) stays in `unallocated_budget_usd`, computed solely from rollout `allocations_json` (excluding proposed future test costs).
4. **Multimodal & A/B Reasoning:** Creative copy, pre-indexed image/video frame descriptions, and `video_segment_metrics` timestamps inform creative recommendations, while `ab_tests` records govern A/B conclusions and future test proposals.

---

## 2. Solution Architecture

To prevent LLM arithmetic errors and `as_of` date leaks while maintaining grounded natural-language reasoning, the solution uses a **4-Stage Hybrid Architecture**:

```text
[marketing_requests.csv Row (case_id, campaign_id, as_of, budget_usd, constraints)]
        │
        ▼
┌──────────────────────────────────────────────────────────────────────┐
│ Stage 1: Deterministic Evidence & Multimodal Tools (Python + Cache)  │
│  • load_brief(campaign_id)                                           │
│  • query_case_performance(case_id, campaign_id, as_of, request_row)  │
│  • query_ab_tests(case_id, as_of, request_row)                       │
│  • inspect_creative(ad_id, case_id, as_of)                           │
└──────────────────────────────────────────────────────────────────────┘
        │  (Structured, as_of-filtered evidence packet + source_ids)
        ▼
┌──────────────────────────────────────────────────────────────────────┐
│ Stage 2: Planner LLM (Structured Pydantic Output via LLMClient)      │
│  • Produces CampaignPlan JSON: allocations, unallocated budget,      │
│    decision metrics, creative edits, A/B comparisons, citations,     │
│    and rationale.                                                    │
└──────────────────────────────────────────────────────────────────────┘
        │  (Draft CampaignPlan JSON)
        ▼
┌──────────────────────────────────────────────────────────────────────┐
│ Stage 3: Deterministic Plan Verifier (tools/verifier.py)             │
│  • Reconciles sum(allocations) + unallocated_budget_usd == budget    │
│  • Validates case_scopes.eligible == 1, scope caps, and ad_limits    │
│  • Enforces settled secondary meets_limit == true on funded rows     │
│  • Checks decision_metrics exactness, schema, and null vs. 0 rules   │
└──────────────────────────────────────────────────────────────────────┘
        │  (Pass/issues list)
        ▼
┌──────────────────────────────────────────────────────────────────────┐
│ Stage 4: Critic / Auditor LLM + Repair Loop (max 2 repairs)          │
│  • Audits draft against raw tool evidence and brief constraints for  │
│    as_of compliance, headroom/unallocated logic, creative refs, and  │
│    test feasibility math; feeds Verifier + Critic errors back to     │
│    repair up to MAX_REPAIRS = 2 times.                               │
└──────────────────────────────────────────────────────────────────────┘
        │
        ▼
[output.csv Row + Per-Case Trace (traces/<case_id>.json) + Usage Stats]
```

### Key Engineering Choices
- **Zero LLM Arithmetic:** All CPAs, `net_value` calculations (`qualifying_outcomes * (unit_value_usd - incentive_cost_usd) - spend_usd`), `numerator / denominator * 100` secondary rates, and scope/ad-limit headroom caps are computed deterministically in `tools/performance.py` and checked in `tools/verifier.py`.
- **One-Time VLM Media Pre-Indexing:** All 88 media assets (`60 .jpg`, `28 .mp4`) were pre-indexed once into `cache/media_descriptions.json` (with extracted video keyframes under `cache/keyframes/` and `cache/media_manifest.json`) aligned to `video_segment_metrics` timestamps, eliminating 500× repeated multimodal API cost at runtime.
- **Per-Role Provider Routing & Fallback Chains:** `agent/llm_client.py` supports independent `BASE_URL`, `API_KEY`, and comma-separated fallback model chains for `planner`, `critic`, `judge`, and `vlm` roles, with automatic `404`/`410`/rate-limit rotation, `response_format` fallback, `Soonest reset` cooldown handling, and JSONL checkpointing (`cache/checkpoint.jsonl`).

---

## 3. Repository & Code Layout

```text
code/
├── main.py                         # Batch CLI entry point -> writes output.csv & traces/
├── requirements.txt                # Python dependencies (pydantic, openai, httpx, opencv-python-headless, pytest)
├── .env.example                    # Multi-provider environment template (copy to code/.env; never commit)
├── README.md                       # Solution & reproduction guide (ships at root of code.zip)
├── agent/
│   ├── __init__.py
│   ├── schemas.py                  # Pydantic v2 CampaignPlan & Critic/Judge models matching output_json.md
│   ├── llm_client.py               # Async OpenAI-compatible client, per-role routing, fallback & usage tracker
│   └── runner.py                   # Evidence gathering -> Planner -> Verifier -> Critic -> repair loop + tracing
├── tools/
│   ├── __init__.py
│   ├── db.py                       # Read-only SQLite URI loaders, in-memory indexes & as_of cutoff helpers
│   ├── briefs.py                   # Parser for dataset/campaign_briefs/*.md
│   ├── performance.py              # Joins scopes, ad_limits, deliveries, outcomes & secondary metrics
│   ├── comparisons.py              # A/B test arm aggregation & isolation helpers
│   ├── creative.py                 # Ad copy + cached VLM descriptions + video_segment_metrics inspection
│   ├── index_media.py              # One-time keyframe extractor & VLM indexer for dataset/media/
│   └── verifier.py                 # Deterministic budget, eligibility, cap, metric & schema validator
├── prompts/
│   ├── phase0_spec.md              # Locked SQLite schema, formula & tool interface specification
│   ├── planner.md                  # System prompt & output rules for Planner / Repair calls
│   ├── critic.md                   # System prompt & audit checklist for Critic calls
│   └── judge.md                    # Rubric for LLM-as-a-Judge evaluation
├── cache/
│   ├── keyframes/                  # Extracted .mp4 keyframe images used for VLM indexing
│   ├── media_descriptions.json     # Pre-indexed visual/text descriptions & timestamps for all 88 media files
│   ├── media_manifest.json         # Keyframe extraction manifest aligned to video segments
│   └── usage_stats.json            # Recorded token/call usage from the 500-case production run
├── traces/                         # 500 scored per-case agent execution traces (<case_id>.json)
├── tests/
│   ├── test_tools.py               # Unit tests for DB cutoff, briefs, comparisons, creative & verifier
│   ├── test_performance.py         # Unit tests for performance rollups & net_value/pending edge cases
│   ├── test_llm_client.py          # Unit tests for JSON parsing, fallback rotation & retry logic
│   ├── test_runner.py              # Unit tests for end-to-end runner & repair loop
│   └── test_evals.py               # Unit tests for evaluator pillars, judge chain & usage reports
└── evaluation/
    ├── main.py                     # Thin CLI shim delegating to run_evals.py
    ├── run_evals.py                # Full evaluator (Evidence + Decision + optional LLM-as-a-Judge)
    ├── evaluation.md               # Final 500-case evaluation verdicts (one row per scored case_id)
    ├── usage_report.md             # Final 500-case model calls, tokens & cost breakdown
    ├── sample_eval_det.md          # 37-sample deterministic validation report (37/37 pass)
    ├── sample_eval_judge.md        # 37-sample full Deterministic + LLM-as-a-Judge report (30/37 pass)
    ├── sample_usage_det.md         # Token usage report for sample deterministic eval
    └── sample_usage_judge.md       # Token usage report for sample LLM-as-a-Judge eval
```

---

## 4. How the Solution Handles Comparisons & Evaluation

### A/B Comparisons & Proposed Tests (`tools/comparisons.py` + `prompts/planner.md`)
- **Completed Comparisons (`status: "analyzed"`):** `query_ab_tests()` loads `ab_tests.sqlite` rows with `reported_on <= as_of`, aggregates every `delivery_id` belonging to each `arm_id` (handling multi-delivery arms), and computes each arm's spend, qualifying outcomes, primary metric, and secondary rate/status. In `prompts/planner.md`, the Planner is instructed to credit an isolated creative element only when `held_fixed` actually holds placement/audience/delivery conditions constant; otherwise it compares full ads and notes any confounding factors.
- **Proposed Future Tests (`status: "proposed"`):** When evidence is pending, inconclusive, or a creative edit (e.g., moving a late product demonstration to `00:00–00:03`) could improve outcomes, the Planner sets `comparison_id: null`, specifies concrete `arms`, `varied`, `held_fixed`, and a quantitative `decision_rule`. When test costs or timelines appear in `question`, `verifier.py` and the Planner check `estimated_cost_usd`, `available_for_test_usd` (`budget_usd - sum(allocations)`), `fits_budget`, and `fits_deadline` against `decision_deadline`.

### How the Evaluator Reviews Decisions (`evaluation/run_evals.py`)
Every generated plan and its execution trace in `traces/<case_id>.json` are evaluated across three pillars:
1. **Evidence Check (Deterministic):** Verifies the trace exists (with `--require-traces`), confirms `load_brief` and `query_case_performance` (plus `query_ab_tests` when `ab_tests` exist) were called, and confirms no post-cutoff `source_id` (`reported_on > as_of` or `delivery_date > as_of`) appears in `evidence_refs_json`.
2. **Decision & Contract Check (Deterministic):** Checks CSV header order, UTF-8 encoding, strict LF line endings, complete `case_id` coverage, `CampaignPlan` Pydantic validation, and `verify_plan()` rules (`sum(allocations) + unallocated_budget_usd == budget_usd`, `eligible == 1`, scope & `ad_limits` caps, settled `meets_limit == true` on funded placements, and exact `decision_metrics_json` recalculation with `null` vs. `0` enforcement).
3. **Reasoning & Comparison Check (LLM-as-a-Judge via `prompts/judge.md`):** Evaluates whether `rationale`, `creative_recommendations_json`, and `comparisons_json` follow logically from `as_of`-filtered evidence, cite accurate copy/image/video timestamps, obey A/B isolation rules, and fully answer the client's `question`.

---

## 5. Setup & Reproduction

### Prerequisites
- Python 3.10+
- An OpenAI-compatible LLM endpoint (or per-role endpoints for Planner, Critic, and Judge) configured in `code/.env`.

### Installation
From the repository root (containing both `dataset/` and `code/`):

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r code/requirements.txt
```

> **Note if extracting `code.zip` directly:** `code/main.py` resolves `REPO_ROOT = CODE_DIR.parent` and `tools/db.py` reads `DATASET_DIR` (defaulting to `<REPO_ROOT>/dataset`). Place the extracted contents of `code.zip` inside `<repo_root>/code/` alongside `<repo_root>/dataset/`, or set `DATASET_DIR=/path/to/dataset` and pass `--output /path/to/output.csv`.

### Configuration (`code/.env`)
Copy `code/.env.example` to `code/.env` (never commit `code/.env` or include it in `code.zip`). `LLMClient` routes each role to its own `<ROLE>_BASE_URL` / `<ROLE>_API_KEY` / `<ROLE>_MODEL` and falls back to `LLM_BASE_URL` / `LLM_API_KEY` when role-specific variables are blank:

```env
# Fallback defaults
LLM_BASE_URL=http://localhost:20128/v1
LLM_API_KEY=replace_with_key
MAX_CONCURRENCY=3
REQUEST_TIMEOUT_SECONDS=120

# Per-role routing (supports comma-separated fallback model chains)
PLANNER_BASE_URL=https://api.groq.com/openai/v1
PLANNER_API_KEY=replace_with_groq_key
PLANNER_MODEL=openai/gpt-oss-120b

CRITIC_BASE_URL=https://api.cerebras.ai/v1
CRITIC_API_KEY=replace_with_cerebras_key
CRITIC_MODEL=replace_with_cerebras_model

JUDGE_BASE_URL=https://openrouter.ai/api/v1
JUDGE_API_KEY=replace_with_openrouter_key
JUDGE_MODEL=replace_with_openrouter_model

VLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
VLM_API_KEY=replace_with_google_ai_studio_key
VLM_MODEL=gemini-2.5-flash
```

### Reproduce `output.csv` (Single Command)
Run from the repository root to process all 500 requests in `dataset/marketing_requests.csv` and write `output.csv` at the repository root:

```bash
python code/main.py
```

By default `code/main.py` resumes from `code/cache/checkpoint.jsonl` if present. To force a clean regeneration from scratch, pass `--no-resume`:

```bash
python code/main.py --no-resume
```

### Additional Verification & Evaluation Commands
```bash
# Run the unit test suite (107 tests)
python -m pytest code/tests -q

# Run on the 37 sample requests
python code/main.py --input dataset/sample_marketing_requests.csv --output sample_pred.csv --no-resume

# Reproduce deterministic evaluation report & usage report on output.csv
python code/evaluation/run_evals.py --requests dataset/marketing_requests.csv --output output.csv --deterministic-only --require-traces

# Run full evaluation including LLM-as-a-Judge (requires JUDGE_MODEL + JUDGE_BASE_URL/LLM_BASE_URL)
python code/evaluation/run_evals.py --requests dataset/marketing_requests.csv --output output.csv --require-traces
```

*(Note: `code/evaluation/run_evals.py` reads `LLM_BASE_URL` and `LLM_API_KEY` for the Judge client; when running Judge evaluation, ensure those default variables point to your Judge endpoint.)*

---

## 6. Verified Run Results, Model Costs & Nondeterminism

### Verified Results (Submitted Run)
- **Unit Test Suite (`python -m pytest code/tests -q`):** **107/107 passed** (verified after all code edits).
- **37-Sample Validation (`sample_pred.csv`):**
  - Deterministic checks (`sample_eval_det.md`): **37/37 (100.0%)** pass.
  - Full Deterministic + LLM-as-a-Judge (`sample_eval_judge.md`): **30/37 (81.1%)** pass (`7` judge-flagged reasoning/wording/test-budget issues).
- **500-Case Production Run (`output.csv` + `code/evaluation/evaluation.md`):**
  - Output contract checks: Header match **PASS**, LF-only line endings **PASS**, `case_id` coverage **500/500**, JSON schema parse **500/500**.
  - Evidence retrieval & `as_of` cutoff check: **500/500 PASS**.
  - Deterministic evaluation (`--deterministic-only --require-traces`, `evaluation.md`): **491/500 (98.2%) PASS** (`9` deterministic decision failures: 2 budget/test math mismatches on `case_238`/`case_268`, 2 scope ID mismatches on `case_293`/`case_442`, 2 ad-limit cap overages on `case_386`/`case_515`, 2 secondary-operator label mismatches on `case_484`/`case_591`, and 1 pending-vs-confirmed mismatch on `case_366`). Note that the 500-case `evaluation.md` was run in `--deterministic-only` mode (LLM-as-a-Judge column marked `SKIP`), while full Judge validation was completed on the 37 sample requests.

### Model Usage & Costs (`code/evaluation/usage_report.md`)
During the 500-request production run, inference rotated across free-tier OpenAI-compatible endpoints (Google AI Studio, NVIDIA NIM, and Sarvam AI) as daily/rate quotas were encountered, tracked via `code/cache/usage_stats.json`:

| Model | Calls | Input Tokens | Output Tokens | Total Tokens | Avg Tokens / Req | Est. Cost (USD) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `gemini-3.1-flash-lite` | 1,060 | 14,433,530 | 699,782 | 15,133,312 | 30,266.62 | $0.000000 |
| `sarvam-105b` | 423 | 8,049,340 | 725,730 | 8,775,070 | 17,550.14 | $0.000000 |
| `nvidia/nemotron-3.5-lightning-30b-a3b` | 28 | 437,153 | 379,533 | 816,686 | 1,633.37 | $0.000000 |
| `gemma-4-31b-it` | 14 | 187,207 | 12,781 | 199,988 | 399.98 | $0.000000 |
| **Total (500 requests)** | **1,525** | **23,107,230** | **1,817,826** | **24,925,056** | **49,850.11** | **$0.000000** |

- **Cost Accounting:** All four models ran under zero-marginal-fee free/developer API quotas (`$0.000000` recorded cost). To estimate commercial API spend on a rerun, set `MODEL_INPUT_COST_PER_1M` and `MODEL_OUTPUT_COST_PER_1M` in `code/.env` before running `run_evals.py`. (In `usage_report.md`, the `Provider` column reflects the default `LLM_PROVIDER` label `OpenAI-Compatible / FreeLLMAPI`.)
- **Media Pre-Indexing:** The 88 assets in `dataset/media/` were pre-cached once in `cache/media_descriptions.json`, so reproducing `output.csv` requires zero VLM calls unless `tools/index_media.py` is re-run explicitly.

### Nondeterminism & Reproducibility Notes
- **Deterministic Core:** All SQLite filtering (`as_of`), primary/secondary metric math, scope/ad-limit checks, and visual/segment caching (`cache/media_descriptions.json`) are 100% deterministic.
- **LLM Variance Sources:** Planner, Critic, and Judge calls use `temperature=0` and strict Pydantic validation, but exact rerun outputs can still vary slightly due to:
  1. Upstream provider non-determinism across remote MoE/inference backends even at `temperature=0`.
  2. Provider/model fallback rotation when a configured endpoint hits rate limits or daily quota (as occurred across Google AI Studio, NVIDIA NIM, and Sarvam AI during the 500-case batch).
  3. Repair-loop branching (`MAX_REPAIRS = 2`) when a Critic or Verifier issue triggers a second synthesis pass, and minor phrasing variations in `rationale`, `finding`, and `proposed_change`.
