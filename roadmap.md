# Execution Roadmap — HackerRank Orchestrate (December 2026)

> **Target Challenge:** *Are the Campaigns Working?* (`interviewstreet/hackerrank-orchestrate-december26`)  
> **Scope:** 30 client campaigns · 37 sample requests (`dataset/sample_marketing_requests.csv`) · 500 scored requests (`dataset/marketing_requests.csv`) · 8 SQLite DBs · 88 media files (60 `.jpg`, 28 `.mp4`)  
> **Deadline:** **Dec 13, 2026, 6:00 PM IST** (followed by a mandatory 30-min camera-on AI Interview window until 7:00 PM IST)  
> **Status:** **Complete (Phases 0–6 Finished)**

## 0. Final Execution Summary

| Phase | Outcome | Verified Result |
| :--- | :--- | :--- |
| **Phase 0** — Schema & Sample Audit | **Done** | Audited 8 SQLite DBs, 30 briefs, 37 samples, 500 scored requests; locked `code/prompts/phase0_spec.md` & `code/agent/schemas.py` (37/37 sample schema pass). |
| **Phase 1A** — Deterministic SQLite Tools | **Done** | Implemented `db.py`, `briefs.py`, `performance.py`, `comparisons.py`, `verifier.py` with strict `as_of` cutoffs and zero-LLM arithmetic. |
| **Phase 1B** — VLM Media Pre-Index | **Done** | Extracted keyframes (`code/cache/keyframes/`) and cached visual/timestamp descriptions for **88/88** assets in `code/cache/media_descriptions.json`. |
| **Phase 1C** — Schemas & Prompts | **Done** | Authored `schemas.py`, `planner.md`, `critic.md`, and `judge.md`. |
| **Phase 2** — Agent Loop & Runner | **Done** | Built `llm_client.py` (per-role routing + fallback chains + cooldowns), `runner.py` (Planner → Verifier → Critic, max 2 repairs), and `main.py` (JSONL checkpointing). |
| **Phase 3** — Evaluator & Judge Suite | **Done** | Built `code/evaluation/run_evals.py` & `code/tests/` (**107/107** pytest pass). |
| **Phase 4** — 37-Sample Validation | **Done** | `sample_pred.csv`: **37/37** deterministic pass (`sample_eval_det.md`); **30/37** full Deterministic + LLM-as-a-Judge pass (`sample_eval_judge.md`). |
| **Phase 5** — Full 500-Request Run & Eval | **Done** | `output.csv`: **500/500** rows generated (0 failures, `1,525` calls / `24,925,056` tokens across `gemini-3.1-flash-lite`, `sarvam-105b`, `nvidia/nemotron-3.5-lightning-30b-a3b`, `gemma-4-31b-it`); **491/500 (98.2%)** deterministic pass (`code/evaluation/evaluation.md`). |
| **Phase 6** — QA & Submission Packaging | **Done** | Validated `output.csv` (500 rows, UTF-8 LF, 0 JSON errors) and packaged `submission/code.zip`, `submission/output.csv`, and `submission/chat_transcript.zip`. |

---

## 1. Dependency & Parallelism Map

Some phases have strict data/contract dependencies, while others can run **in parallel** across your agents to maximize speed and preserve Kiro credits.

```mermaid
flowchart TD
    P0["Phase 0: Schema & Sample Audit<br/>(Antigravity Pro)"] --> P1A["Phase 1A: Deterministic SQLite Tools<br/>(Kiro Pro Plus)"]
    P0 --> P1B["Phase 1B: One-Time VLM Media Pre-Index<br/>(Pair / VLM Script)"]
    P0 --> P1C["Phase 1C: Pydantic Output & Prompt Design<br/>(Antigravity Pro)"]

    P1A --> P2["Phase 2: Planner + Critic Agent Loop<br/>(Kiro Pro Plus + OpenCode/FreeLLMAPI)"]
    P1B --> P2
    P1C --> P2

    P1A --> P3["Phase 3: Evaluator & Judge Suite<br/>(Antigravity Pro)"]
    P1C --> P3

    P2 --> P4["Phase 4: 37-Sample Validation & Prompt Tuning<br/>(Antigravity Pro + Zed + FreeLLMAPI)"]
    P3 --> P4

    P4 --> P5["Phase 5: Full 500-Request Run & Full Eval<br/>(OpenCode/FreeLLMAPI + Antigravity Pro)"]
    P5 --> P6["Phase 6: QA, Packaging & Submission<br/>(Zed + Antigravity Pro)"]
```

### Parallelism Summary

| Parallel Track | Phases That Run Together | Why They Can Run Concurrently | Synchronization Point |
| :--- | :--- | :--- | :--- |
| **Track 1 (Core Build)** | **1A** (Kiro) + **1B** (Pair/VLM) + **1C** (Antigravity) | Once Phase 0 locks down the SQLite schemas and Pydantic output contract, SQLite query tools (`1A`), media keyframe/VLM indexing (`1B`), and prompt/schema engineering (`1C`) touch completely disjoint files. | All three merge into **Phase 2** (`code/agent/`). |
| **Track 2 (Agent vs. Eval)** | **Phase 2** (Kiro) + **Phase 3** (Antigravity) | Once `output_json.md` schema and SQLite tools exist, Antigravity can build `code/evaluation/run_evals.py` against `sample_output.csv` while Kiro wires the Planner + Critic runtime in `code/agent/`. | Both converge in **Phase 4** (running evals on the 37 sample cases). |
| **Strict Sequential** | **Phase 0 → (1A/1B/1C) → 4 → 5 → 6** | You cannot tune prompts (`4`) before the loop & evals exist (`2`, `3`); you should not burn a 500-row run (`5`) until the 37-sample eval pass rate is solid (`4`); you cannot package (`6`) until `output.csv`, `evaluation.md`, and `usage_report.md` are generated (`5`). | Final submission gate before 6:00 PM IST. |

---

## 2. Detailed Phase-by-Phase Roadmap

### Phase 0 — Schema, Cutoff & Sample Contract Audit *(Sequential Gate)*
- **Lead Agent:** **Antigravity Pro**
- **Depends On:** None (Start immediately)
- **Can Run in Parallel With:** Nothing (everything depends on locked schemas)
- **Tasks:**
  1. Inspect row samples and edge cases across all 8 SQLite DBs:
     - `case_scopes.sqlite` (`case_scopes`)
     - `ad_limits.sqlite` (`ad_limits`)
     - `ads.sqlite` (`ads`)
     - `delivery_report.sqlite` (`delivery_report`)
     - `outcome_reports.sqlite` (`outcome_reports`)
     - `secondary_reports.sqlite` (`secondary_reports`)
     - `ab_tests.sqlite` (`ab_tests`)
     - `video_segment_metrics.sqlite` (`video_segment_metrics`)
  2. Inspect all 37 rows of `dataset/sample_marketing_requests.csv` vs. `dataset/sample_output.csv` and `dataset/campaign_briefs/*.md` to catalog every objective type (`cost_per_outcome`, `net_value`, `max_confirmed_outcomes`, etc.), secondary limit operator, `as_of` filtering edge case, A/B test price/deadline calculation, and peer-benchmark case.
  3. Define the canonical JSON/Pydantic contract and `code/` directory skeleton (`code/tools/`, `code/agent/`, `code/prompts/`, `code/cache/`, `code/evaluation/`, `code/main.py`).
- **Exit Criteria:** Written schema contract + edge-case checklist ready for Kiro and Antigravity.

---

### Phase 1A — Deterministic SQLite & Math Tools *(Parallel Track A)*
- **Lead Agent:** **Kiro Pro Plus** *(credit-efficient: give exact SQLite schemas and function signatures from Phase 0)*
- **Depends On:** Phase 0
- **Can Run in Parallel With:** Phase 1B, Phase 1C
- **Tasks:**
  1. Build `code/tools/db.py` and `code/tools/briefs.py` to load `dataset/campaign_briefs/*.md` and query the 8 SQLite DBs read-only.
  2. Build `get_case_evidence(case_id, campaign_id, as_of)`:
     - Filters `delivery_report`, `outcome_reports`, `secondary_reports`, `ab_tests`, `ad_limits`, and `video_segment_metrics` strictly by `as_of` (`reported_on <= as_of`, `delivery_date <= as_of`, `effective_on <= as_of`, checking `settles_on > as_of` to flag `pending` vs `confirmed` vs `partial_window`).
     - Computes exact primary metrics (CPA, net value, confirmed count) and secondary rates (`numerator / denominator * 100`) in Python—never letting the LLM do raw arithmetic.
  3. Build `verify_plan(plan, brief, scopes, ad_limits)`:
     - Validates `sum(allocations) + unallocated_budget_usd == budget_usd`.
     - Checks `case_scopes.eligible == 1` and `allocation_usd <= case_scopes.max_spend_usd` and `ad_limits` caps.
     - Checks `secondary.meets_limit` logic and exact `output_json.md` schema compliance (`null` for pending, `0` for measured zero).
- **Exit Criteria:** Unit tests pass on 5 diverse sample `case_id`s (`case_01`–`case_05`, plus a `net_value` case and a video-segment case), matching the exact numbers in `sample_output.csv`.

---

### Phase 1B — One-Time VLM Media Pre-Indexing *(Parallel Track B)*
- **Lead Agent:** **Pair ($30 credits) or Antigravity-authored Python + VLM Script**
- **Depends On:** Phase 0 (`ads.sqlite` `media_path` mapping)
- **Can Run in Parallel With:** Phase 1A, Phase 1C
- **Tasks:**
  1. Write `code/tools/index_media.py` to scan the **88** assets in `dataset/media/` (**60 `.jpg`** + **28 `.mp4`**).
  2. For `.mp4` files: extract keyframes (e.g., at 0s, 1s, 2s, ... plus scene boundaries) with exact `MM:SS` timestamps matching `video_segment_metrics.sqlite` windows (`segment_start_ms`, `segment_end_ms`).
  3. Pass each image / keyframe strip through a VLM once to produce structured JSON in `code/cache/media_descriptions.json`: visual subjects, on-screen text/offers, product/CTA timing, and potential mismatch flags (e.g., misleading free-trial claims or late product demo).
  4. Expose `inspect_creative(ad_id)` in `code/tools/creative.py` combining `ads.sqlite` (`ad_copy`, `cta`, `ad_source`, `brand`) + cached VLM description + `video_segment_metrics` engagement.
- **Exit Criteria:** `code/cache/media_descriptions.json` covers all 88 media files (verified 88/88 present, zero missing paths).

---

### Phase 1C — Pydantic Schemas & Planner/Critic Prompts *(Parallel Track C)*
- **Lead Agent:** **Antigravity Pro**
- **Depends On:** Phase 0
- **Can Run in Parallel With:** Phase 1A, Phase 1B
- **Tasks:**
  1. Implement `code/agent/schemas.py` with strict Pydantic v2 models for all 7 structured fields (`allocations_json`, `unallocated_budget_usd`, `decision_metrics_json`, `creative_recommendations_json`, `comparisons_json`, `evidence_refs_json`, `rationale`).
  2. Craft `code/prompts/planner.md` with clear decision rules:
     - When to fund vs. leave budget in `unallocated_budget_usd` (pending secondary reports, failed secondary limits, exhausted scope caps, `max_spend_usd = 0`).
     - When to cite `video_segment_metrics` timestamps / image details / copy lines.
     - How to format `analyzed` vs. `proposed` entries in `comparisons_json` (including `estimated_cost_usd`, `available_for_test_usd`, `fits_budget`, `fits_deadline` when test pricing/deadlines are present).
  3. Craft `code/prompts/critic.md` to audit every draft against raw tool outputs and brief constraints.
- **Exit Criteria:** Schemas validate every row of `dataset/sample_output.csv` with 0 schema errors.

---

### Phase 2 — Planner + Critic Agent Loop & Runner *(Integration)*
- **Lead Agent:** **Kiro Pro Plus** (wiring) + **OpenCode / FreeLLMAPI** (runtime LLM calls)
- **Depends On:** Phase 1A, Phase 1B, Phase 1C
- **Can Run in Parallel With:** Phase 3 (once tool/schema interfaces are frozen)
- **Tasks:**
  1. Build `code/agent/runner.py`:
     - Tool-calling / evidence-retrieval step recording every tool call and returned `source_id`s in a per-case trace (`code/traces/<case_id>.json`).
     - **Planner LLM** call via OpenCode/FreeLLMAPI producing structured JSON.
     - **Deterministic Verifier** (`verify_plan`) check.
     - **Critic LLM** call checking: (a) secondary limit compliance, (b) `as_of` cutoff compliance, (c) unallocated budget justification, (d) numeric grounding against tool outputs, (e) comparison/test feasibility math. Up to 2 repair retries if Critic or `verify_plan` flags an issue.
  2. Build `code/main.py`:
     - Async/thread-pool batch runner with rate-limit backoff, JSONL checkpointing (resume without losing completed cases), token/cost accounting per model, and strict UTF-8 LF `output.csv` writer.
- **Exit Criteria:** `python code/main.py --input dataset/sample_marketing_requests.csv --output sample_pred.csv` runs end-to-end cleanly.

---

### Phase 3 — Evaluator & LLM-as-a-Judge Suite *(Parallel with Phase 2)*
- **Lead Agent:** **Antigravity Pro** (builder) + **OpenCode / FreeLLMAPI** (runtime judge)
- **Depends On:** Phase 1A, Phase 1C
- **Can Run in Parallel With:** Phase 2
- **Tasks:**
  1. Build `code/evaluation/run_evals.py` evaluating every run across all 3 required pillars:
     - **Evidence Check (Deterministic):** Trace confirms brief, scope, performance, and creative/AB tools were called; all cited `source_id`s exist and respect `as_of`.
     - **Decision Check (Deterministic):** Header/column match, valid JSON arrays, budget reconciliation, scope eligibility, `max_spend_usd` / `ad_limits` compliance, and zero funded placements violating `secondary_limit_pct`.
     - **Reasoning & Comparison Check (LLM-as-a-Judge):** Grades claim-to-evidence grounding, creative citation accuracy, A/B comparison isolation logic, and proposed test feasibility/decision rules.
  2. Emit `code/evaluation/evaluation.md` (one verdict per `case_id` with reason and steps) and `code/evaluation/usage_report.md` (per-model calls, input/output tokens, averages, and costs).
- **Exit Criteria:** Evaluator runs cleanly on `dataset/sample_output.csv` (sanity baseline ~100% pass) and outputs formatted `evaluation.md` & `usage_report.md`.

---

### Phase 4 — 37-Sample Validation & Prompt/Tool Iteration *(Tuning Gate)*
- **Lead Agents:** **Antigravity Pro** (root-cause fixes) + **Zed Student** (diff inspection) + **OpenCode / FreeLLMAPI** (runs)
- **Depends On:** Phase 2, Phase 3
- **Can Run in Parallel With:** Nothing (iterative tuning loop)
- **Tasks:**
  1. Run the full agent + evaluator on all **37** sample requests (`dataset/sample_marketing_requests.csv`).
  2. Compare `sample_pred.csv` against `dataset/sample_output.csv` in Zed / Python diff script: check allocation accuracy, `unallocated_budget_usd` match, `decision_metrics_json` exactness, `creative_recommendations_json`, and `comparisons_json`.
  3. Fix systemic tool bugs (e.g., `net_value` calculation, multi-delivery arm pooling in `ab_tests`, pending `settles_on` edge cases) and refine Planner/Critic prompts.
- **Exit Criteria:** Deterministic checks pass 37/37 on samples, allocations & `unallocated_budget_usd` match or exceed baseline logic, and Critic catch-and-repair rate is verified.

---

### Phase 5 — Full 500-Request Production Run & Evaluation *(Execution)*
- **Lead Agents:** **OpenCode / FreeLLMAPI** (inference) + **Antigravity Pro** (monitoring & verification)
- **Depends On:** Phase 4
- **Can Run in Parallel With:** Updating `code/README.md` and prepping `agent_trace_instructions.md` export steps (Zed)
- **Tasks:**
  1. Run `python code/main.py` against `dataset/marketing_requests.csv` to generate `output.csv` at the repository root (with checkpointing enabled).
  2. Run `python code/evaluation/run_evals.py` on the 500 scored traces + `output.csv` to produce final `code/evaluation/evaluation.md` (500 verdicts) and `code/evaluation/usage_report.md`.
  3. If any case fails deterministic validation, fix the underlying code/prompt in `code/` and rerun—**never** hand-edit `output.csv`.
- **Exit Criteria:** `output.csv` has 501 lines (header + 500 `case_id`s), `evaluation.md` has 500 verdicts, `usage_report.md` reflects the exact final run.

---

### Phase 6 — Final QA, Trace Export & Submission Packaging *(Finish)*
- **Lead Agents:** **Zed Student** (manual QA) + **Antigravity Pro** (packaging & verification)
- **Depends On:** Phase 5
- **Can Run in Parallel With:** Nothing (final verification gate)
- **Tasks:**
  1. Validate `output.csv` (UTF-8, LF line endings, compact single-line JSON arrays, `null` vs `0`, 500/500 `case_id` coverage).
  2. Verify `code/` contains zero API keys, `.env`, `.venv`, `__pycache__`, or `dataset/` copies; test fresh extraction of `code.zip` and verify `code/README.md` reproduction command works.
  3. Finalize `log.txt` (UTF-8, LF, all turns recorded), export coding-agent traces into `agent-trace.zip` per `agent_trace_instructions.md`, and build `chat_transcript.zip` (`log.txt` + `agent-trace.zip` at root).
  4. Upload `code.zip`, `output.csv`, and `chat_transcript.zip` on HackerRank before **Dec 13, 6:00 PM IST**, then complete the 30-min camera-on AI Interview (open until **7:00 PM IST**).
