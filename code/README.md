# Are the Campaigns Working? — End-to-End Solution Guide

> **Challenge:** HackerRank Orchestrate · December 2026  
> **Task:** Build an evidence-grounded AI marketing-budget agent and end-to-end evaluator across 30 client campaigns and 500 scored budget-review requests.

---

## 1. Problem Statement Summary

At budget review time, a marketing agency must decide where each client's remaining budget should go across **30 client campaigns** (`dataset/campaign_briefs/*.md`) and **500 scored requests** (`dataset/marketing_requests.csv`, plus 37 worked samples in `dataset/sample_marketing_requests.csv` / `dataset/sample_output.csv`).

Each request provides:
- A `case_id`, `campaign_id`, `question`, `as_of` (strict evidence cutoff date), `decision_deadline`, `budget_usd`, `objective` (e.g., `cost_per_outcome`, `net_value`, `max_confirmed_outcomes`), `success_event`, and a `secondary_metric` with an operator and limit (`secondary_operator`, `secondary_limit_pct`, e.g., `seven_day_uninstall_rate <= 10%` or `late_gift_fulfillment_rate <= 6%`).

To produce a valid plan, the agent must join and reason across **8 SQLite databases**, **30 Markdown campaign briefs**, and **88 creative media assets** (`60 .jpg` images and `28 .mp4` videos):

| Data Source | Role in Decision |
| :--- | :--- |
| `dataset/campaign_briefs/*.md` | Client goal, qualifying outcome rules, audience, budget, and constraints |
| `dataset/case_scopes.sqlite` (`case_scopes`) | Candidate placements (`scope_id`), markets/audiences/devices/languages, `eligible` flag, and scope `max_spend_usd` caps |
| `dataset/ad_limits.sqlite` (`ad_limits`) | Ad-specific spend/capacity caps effective by `as_of` |
| `dataset/ads.sqlite` (`ads`) & `dataset/media/` | Client (`ad_source`) and peer/competitor ad copy, CTA, brand, and `.jpg`/`.mp4` paths |
| `dataset/delivery_report.sqlite` (`delivery_report`) | Historical impressions, clicks, interactions, video starts, and `spend_usd` by `delivery_id` and `delivery_date` |
| `dataset/outcome_reports.sqlite` (`outcome_reports`) | Funnel counts, qualifying outcomes, `reported_on`, `settles_on`, and `measurement_definition` |
| `dataset/secondary_reports.sqlite` (`secondary_reports`) | Secondary metric `numerator`, `denominator`, `window_days`, `reported_on`, and `settles_on` |
| `dataset/ab_tests.sqlite` (`ab_tests`) | Completed A/B test arms, `delivery_id` mappings, `changed_element`, `held_fixed`, and `reported_on` |
| `dataset/video_segment_metrics.sqlite` (`video_segment_metrics`) | Video playback retention and CTA clicks by timestamp (`segment_start_ms`–`segment_end_ms`) |

### Core Challenges
1. **Strict `as_of` Evidence Cutoff:** Reports with `reported_on > as_of` must not leak into the decision; metrics with `settles_on > as_of` must be reported as `pending` (`null` value, `meets_limit: null`).
2. **Primary Objective vs. Secondary Guardrail:** An ad with the lowest CPA or highest clicks must be rejected if it breaches `secondary_limit_pct` or lacks settled evidence.
3. **Unallocated Budget Discipline:** Unsupported spend (when eligible scopes cap out, results are pending, or variants fail guardrails) must remain in `unallocated_budget_usd`, which is calculated solely from rollout allocations (excluding proposed future test costs).
4. **Multimodal & A/B Reasoning:** When the request involves creative choices or comparisons, the agent must inspect copy, images, or video timestamps, analyze completed `ab_tests` (crediting isolated elements only when `held_fixed` supports it), and propose feasible future A/B tests (`estimated_cost_usd`, `available_for_test_usd`, `fits_budget`, `fits_deadline`).

---

## 2. End-to-End Solution Architecture

Instead of fragile pure-Python heuristics (penalized by scoring) or single-shot LLM prompts (which hallucinate SQL joins and arithmetic), we use a **4-Stage Hybrid Architecture**:

```text
[marketing_requests.csv Row (case_id, campaign_id, as_of, budget_usd, constraints)]
        │
        ▼
┌──────────────────────────────────────────────────────────────────────┐
│ Stage 1: Deterministic Evidence & Multimodal Tools (Python + VLM)    │
│  • get_campaign_context(case_id, campaign_id, as_of)                 │
│  • query_performance(case_id, as_of) -> exact rates, CPAs, statuses  │
│  • query_ab_tests(case_id, campaign_id, as_of) -> arm rollups        │
│  • inspect_creative(ad_id) -> ads.sqlite + cached VLM + video segs   │
└──────────────────────────────────────────────────────────────────────┘
        │  (Structured, grounded evidence packet + source_ids)
        ▼
┌──────────────────────────────────────────────────────────────────────┐
│ Stage 2: Planner LLM (Structured Pydantic Output via FreeLLMAPI)     │
│  • Selects eligible allocations, computes unallocated budget,        │
│    synthesizes creative edits (exact copy/image/timestamp refs),     │
│    analyzes/proposes A/B tests, and attaches evidence_refs_json.     │
└──────────────────────────────────────────────────────────────────────┘
        │  (Draft CampaignPlan JSON)
        ▼
┌──────────────────────────────────────────────────────────────────────┐
│ Stage 3: Deterministic Plan Verifier (Python Guardrail Check)        │
│  • Checks sum(allocations) + unallocated == budget_usd               │
│  • Checks case_scopes.eligible == 1, scope caps, and ad_limits       │
│  • Checks secondary meets_limit == true on funded placements         │
│  • Checks output_json.md schema, compact JSON, null vs 0 rules       │
└──────────────────────────────────────────────────────────────────────┘
        │  (Pass or exact error list)
        ▼
┌──────────────────────────────────────────────────────────────────────┐
│ Stage 4: Critic / Auditor LLM Loop (Self-Verification Pass)          │
│  • Audits Draft vs Brief + Raw Tool Outputs for:                     │
│    1) as_of leakage or ungrounded numbers                            │
│    2) Unsupported spend wrongly allocated instead of unallocated     │
│    3) Missing creative timestamps/details or test feasibility math   │
│  • On any failure from Stage 3 or 4 -> feeds errors back (max 2x)    │
└──────────────────────────────────────────────────────────────────────┘
        │
        ▼
[output.csv Row + Per-Case Trace (traces/<case_id>.json) + Token Usage]
```

### Why This Design Wins
- **Zero LLM Arithmetic Errors:** All sums, CPAs, net-value calculations, and `numerator / denominator` secondary rates are computed deterministically in Python tools from SQLite records filtered by `as_of`.
- **High-Throughput VLM Caching:** The 88 media files (`60 .jpg`, `28 .mp4`) are pre-indexed once with keyframe extraction (`MM:SS` timestamps) and a VLM into `code/cache/media_descriptions.json`, so `inspect_creative()` provides accurate visual/timestamp evidence across all 500 requests at near-zero runtime cost.
- **Critic Compensates for Mid-Tier Models:** Using high-volume free tokens (`OpenCode / FreeLLMAPI`) to run an explicit **Critic/Auditor** pass catches constraint breaches, `as_of` slips, and missing citations before writing `output.csv`.

---

## 3. Repository & Code Layout

```text
code/
├── main.py                       # CLI entry point: batch-runs requests -> ../output.csv
├── requirements.txt              # Python dependencies (pydantic, openai/httpx, opencv-python, etc.)
├── .env.example                  # API base URL / model configuration template (no real keys)
├── README.md                     # This file (included in code.zip)
├── cache/
│   └── media_descriptions.json   # Pre-indexed VLM descriptions + timestamps for all 88 media files
├── tools/
│   ├── db.py                     # Read-only SQLite connectors & as_of date helpers
│   ├── briefs.py                 # Parser for dataset/campaign_briefs/*.md
│   ├── performance.py            # Joins scopes, limits, deliveries, outcomes, secondary metrics
│   ├── comparisons.py            # A/B test arm aggregation & isolation checks
│   ├── creative.py               # Ad copy + cached VLM visual/video-segment inspection
│   ├── index_media.py            # One-time keyframe extractor + VLM indexer for dataset/media/
│   └── verifier.py               # Deterministic budget, eligibility, cap, and schema validator
├── agent/
│   ├── schemas.py                # Pydantic v2 models matching dataset/output_json.md
│   ├── llm_client.py             # Async OpenAI-compatible client (FreeLLMAPI) + token/cost tracker
│   └── runner.py                 # Evidence gathering -> Planner -> Verifier -> Critic loop + tracing
├── prompts/
│   ├── planner.md                # System prompt & output rules for Planner
│   ├── critic.md                 # System prompt & audit checklist for Critic
│   └── judge.md                  # Rubric for LLM-as-a-Judge evaluator
├── traces/                       # Scored per-case agent execution traces (<case_id>.json)
└── evaluation/
    ├── run_evals.py              # Full evaluator (Evidence + Reasoning + Decision checks)
    ├── evaluation.md             # Generated: one verdict per scored case_id
    └── usage_report.md           # Generated: per-model calls, tokens, and cost report
```

---

## 4. How the Solution Handles Key Requirements

### A/B Comparisons & Future Test Proposals
- **Completed Tests (`status: "analyzed"`):** `query_ab_tests()` resolves `comparison_id` and `arm_id` records from `ab_tests.sqlite` where `reported_on <= as_of`, aggregates each arm's deliveries, and passes arm-level spend, qualifying outcomes, secondary rates, `changed_element`, and `held_fixed` to the Planner. The Planner credits an individual creative element only when `held_fixed` isolates it; otherwise it compares full ads.
- **Proposed Tests (`status: "proposed"`):** When evidence is pending, inconclusive, or a creative edit (e.g., moving a late video demo to `00:00–00:03`) could improve performance, the Planner sets `comparison_id: null`, defines `arms`, `varied`, `held_fixed`, and a quantitative `decision_rule`. When test prices or deadlines appear in `question`, `verifier.py` and the Planner compute `estimated_cost_usd` (both arms + fees), `available_for_test_usd` (`budget_usd - sum(allocations)`), `fits_budget`, and `fits_deadline`.

### Evaluator Design (`code/evaluation/run_evals.py`)
Every scored request in `output.csv` and its trace in `code/traces/` is evaluated across three axes:
1. **Evidence Retrieval:** Verifies the trace retrieved brief, scope, performance, and (when relevant) creative/comparison records, and that every `source_id` in `evidence_refs_json` exists and satisfies `reported_on <= as_of`.
2. **Reasoning & Grounding:**
   - Deterministic check: Recomputes `primary` and `secondary` values in `decision_metrics_json` from SQLite to confirm exact calculation and `pending` (`null`) vs. `0` handling.
   - LLM-as-a-Judge: Checks that `rationale`, `creative_recommendations_json`, and `comparisons_json` follow logically from cited evidence and respect A/B isolation rules.
3. **Decision & Constraints:** Verifies CSV header, JSON syntax, `sum(allocations) + unallocated_budget_usd == budget_usd`, `case_scopes.eligible == 1`, scope/ad spend caps, and `secondary.meets_limit == true` for all funded placements.

Outputs:
- `code/evaluation/evaluation.md`: One Pass/Fail verdict per scored `case_id` with failure reasons and verified steps.
- `code/evaluation/usage_report.md`: Model-by-model breakdown (Planner, Critic, Judge, VLM indexer) of call counts, input/output tokens, totals, per-request averages, and estimated USD cost.

---

## 5. Setup & Reproduction

### Prerequisites
- Python 3.10+
- An OpenAI-compatible LLM endpoint configured via environment variables (copy `code/.env.example` to `code/.env` — never commit or zip `.env`).

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -r code/requirements.txt
```

### Configuration (`code/.env`)
```env
LLM_BASE_URL=http://localhost:20128/v1
LLM_API_KEY=your_api_key_here
PLANNER_MODEL=<your-planner-model>
CRITIC_MODEL=<your-critic-model>
JUDGE_MODEL=<your-judge-model>
MAX_CONCURRENCY=8
```

### Reproduce `output.csv` (Single Command)
Run from the repository root (so `dataset/` is read from `./dataset` and `output.csv` is written to `./output.csv`):

```bash
python code/main.py
```

Optional flags for sample validation or resuming:
```bash
# Validate on the 37 sample requests first
python code/main.py --input dataset/sample_marketing_requests.csv --output sample_pred.csv

# Run evaluator & generate evaluation/evaluation.md + evaluation/usage_report.md
python code/evaluation/run_evals.py --requests dataset/marketing_requests.csv --output output.csv
```

---

## 6. Model Costs, Caching & Nondeterminism Notes

- **Costs:** Primary inference runs through `OpenCode / FreeLLMAPI` (zero marginal API fee within the 500M token/month tier) with deterministic SQLite aggregation and pre-cached VLM media descriptions (`code/cache/media_descriptions.json`) keeping per-request token usage bounded. Exact token counts and estimated equivalent costs are recorded in `code/evaluation/usage_report.md`.
- **Nondeterminism:** To minimize run-to-run variance across 500 requests, we set `temperature=0` on Planner, Critic, and Judge calls, enforce strict Pydantic JSON schemas, and ground all arithmetic and `as_of` filtering in deterministic Python tools. Remaining minor variance is limited to natural-language phrasing in `rationale`, `finding`, and `proposed_change` fields.
