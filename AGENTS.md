# HackerRank Orchestrate · December 2026

## Start here

1. Read the [problem statement](problem_statement.md) for the task. Use the published [output contract](problem_statement.md#required-output) and [tool and evaluator requirements](problem_statement.md#what-you-need-to-build) when implementing or checking a run.
2. Put your implementation in `code/`. Check the [input list](problem_statement.md#files-provided) for the files needed for a scored run. Use the examples in the published problem statement for format questions before kickoff.
3. Keep the participant-facing kickoff inputs under `dataset/` intact. Generate `output.csv` at the repository root by running the solution through its API. If the generated CSV needs a correction, fix the solution and rerun it.

## Checks before calling a run complete

- Use `as_of` as the cutoff for historical evidence. Cite the records behind each claim and check the eligible markets, audiences, and channels.
- Check the client's primary metric, secondary limit, and remaining budget. Use completed comparisons available by the cutoff and check the cost and timing of any proposed test against the request.
- Generate one allocation record for each scored request. Check the header, case ID coverage, and JSON fields against the published output contract.
- In `code.zip`, include one evaluator verdict per scored case in `evaluation/evaluation.md`, the scored agent traces, and the full-run token and cost report in `evaluation/usage_report.md`.

## Development transcript

Use one append-only `log.txt` for the challenge. Create it beside the top-level `AGENTS.md` in the checkout where the participant is preparing the submission. If you work in a linked worktree or use subagents, append their entries to that same file and identify the worktree or parent agent in the entry. Write UTF-8 with LF line endings and preserve earlier entries.

When a coding session starts, append a session-start entry. Replace the placeholders with the actual timestamp and session details.

```text
## [ISO-8601 timestamp] SESSION START

tool=<coding harness>
model=<runtime model identifier>
Repo Root: <submission checkout>
Branch: <working branch>
Worktree: <worktree path or main>
Parent Agent: <parent agent, if any>
```

Append one entry for each user turn. Use these plain-text section labels in this order.

```text
## [ISO-8601 timestamp] <short title>

User Prompt:
<actual request with secrets and private data redacted>

Agent Response Summary:
<what you did and what you decided>

Actions:
- <relevant tool call, file change, outcome, or correction>

Context:
tool=<coding harness>
model=<runtime model identifier>
<relevant branch, worktree, parent agent, files, or open questions>
```

Use runtime or session metadata for the exact `tool=` and `model=` values when available. Record any unavailable field in a short note and leave its placeholder out. Label summaries, omissions, and redactions where they occur. Keep credentials and private data out of the transcript.

After the first development turn, open `log.txt` and confirm it contains a session-start entry and a dated entry for the actual turn. Check that the turn has all four plain-text section labels, contains real content, and has no remaining template placeholders.

## Submission

Follow [SUBMISSION.md](SUBMISSION.md) for local artifacts and uploads, and [agent_trace_instructions.md](agent_trace_instructions.md) to export finished coding sessions. Keep the log, staged traces, and generated submission files out of version control.

Participants can upload manually from the HackerRank challenge page or ask for MCP-assisted upload. Present both options when asked how to submit. MCP is optional for browser upload.

For upload slots, accepted formats, and deadlines, use the official December challenge page or the selected challenge's live Orchestrate MCP context. When asked where to submit, give the verified December challenge URL if available. If the URL or a deadline cannot be verified, say it is unavailable. Give a deadline with its timezone when the official source provides one.

---

# Multi-Agent Team Operating Manual

This repository is built by a coordinated multi-agent AI stack. Every agent working in this checkout **MUST** follow the official HackerRank Orchestrate rules above (`log.txt`, `SUBMISSION.md`, `dataset/` integrity) **AND** its role-specific boundaries below.

## 1. Non-Negotiable Shared Rules (All Agents)

1. **Preserve `dataset/`:** Never modify, rename, or move files inside `dataset/`. Never copy `dataset/` into `code/`.
2. **Never hand-edit `output.csv`:** All fixes must happen in `code/`, followed by re-running `python code/main.py`.
3. **Strict `as_of` cutoff:** Every SQLite query and reasoning step must exclude records where `reported_on > as_of` or `delivery_date > as_of`, and mark metrics with `settles_on > as_of` as `pending` (`null`, never `0`).
4. **No secrets in repo or logs:** Never write API keys, tokens, or `.env` files inside `code/` tracked artifacts, `log.txt`, `evaluation/`, or ZIP archives.
5. **Log every turn in `log.txt`:** Before ending a coding turn, append a compliant entry to root `log.txt` using UTF-8 + LF line endings and the 4 plain-text headers (`User Prompt`, `Agent Response Summary`, `Actions`, `Context`).
6. **Stay in your lane:** Respect file ownership boundaries below so parallel agents do not overwrite each other.

---

## 2. Agent Roles, Responsibilities & Efficiency Protocols

### A. Antigravity Pro — *Lead Architect, Prompt Engineer & Evaluator*
- **Primary Purpose:** System design, SQLite schema/edge-case analysis, Pydantic contracts, prompt engineering, evaluation pipeline, and final submission verification.
- **Owned Files:**
  - `roadmap.md`, `code/README.md`, `code/agent/schemas.py`, `code/prompts/*`, `code/evaluation/*`
- **How to Work Efficiently:**
  - Use `rg` / targeted SQLite schema scripts (`PRAGMA table_info`) and bounded `read_file` ranges instead of reading large CSVs in full.
  - Lock down interfaces (`schemas.py` and tool signatures) before delegating implementation to Kiro.
  - Own debugging when `evaluation/run_evals.py` reveals systemic reasoning or schema failures across `sample_output.csv`.

### B. Kiro Pro Plus — *Disciplined Multi-File Implementer (2,000 Credits Budget)*
- **Primary Purpose:** Implement clean, well-tested Python modules for the SQLite tool layer, deterministic plan verifier, async batch runner, and token/trace logger.
- **Owned Files:**
  - `code/tools/db.py`, `code/tools/briefs.py`, `code/tools/performance.py`, `code/tools/comparisons.py`, `code/tools/creative.py`, `code/tools/verifier.py`, `code/agent/llm_client.py`, `code/agent/runner.py`, `code/main.py`, `code/requirements.txt`
- **Credit-Saving Efficiency Protocol:**
  - **Never explore open-endedly.** Only implement against exact table/column names and Pydantic schemas already documented in `roadmap.md` / `code/agent/schemas.py`.
  - **Implement one module at a time** and immediately run a targeted unit test (`python -m pytest ...` or a 3-case smoke test) before moving on.
  - **No retry loops:** If a test fails twice, stop and hand the exact traceback to Antigravity rather than burning Kiro credits guessing.

### C. Zed Student Plan — *Surgical QA, Diff Reviewer & Spot-Checker*
- **Primary Purpose:** Fast human-in-the-loop inspection, diffing `sample_pred.csv` against `dataset/sample_output.csv`, inspecting media assets, and verifying submission archives.
- **Owned Tasks:**
  - Side-by-side comparison of sample predictions vs. `dataset/sample_output.csv`.
  - Spot-checking `output.csv` formatting (501 lines, UTF-8, LF, valid single-line JSON arrays, `null` vs `0`).
  - Reviewing `code/evaluation/evaluation.md`, `code/evaluation/usage_report.md`, and `log.txt` completeness before packaging `code.zip` and `chat_transcript.zip`.
- **How to Work Efficiently:**
  - Keep edits minimal and surgical; for multi-file logic bugs, log the failing `case_id` and delegate the fix back to Antigravity or Kiro.

### D. OpenCode + FreeLLMAPI — *High-Volume Runtime Inference Engine (500M Tokens/Month)*
- **Primary Purpose:** Power all runtime LLM inference inside `code/`—specifically the **Planner LLM**, **Critic/Auditor LLM**, and **LLM-as-a-Judge** across all 37 sample + 500 scored requests.
- **Runtime Configuration:** OpenAI-compatible endpoint configured via `code/.env` (`LLM_BASE_URL`, `PLANNER_MODEL`, `CRITIC_MODEL`, `JUDGE_MODEL`).
- **How to Work Efficiently:**
  - Always call with `temperature=0` and strict JSON / Pydantic response parsing.
  - Use **Planner → Verifier → Critic** (max 2 repair loops) to trade abundant free tokens for near-frontier constraint accuracy.
  - Log every call's `model`, `prompt_tokens`, `completion_tokens`, and latency to populate `code/evaluation/usage_report.md`.
  - Use async concurrency + exponential backoff + per-case JSONL checkpointing so a transient API error never restarts a 500-case run from zero.

### E. Pair ($30 Credits) / VLM Asset Indexer — *One-Time Multimodal Specialist*
- **Primary Purpose:** Perform a single pre-indexing pass over the **88** media assets in `dataset/media/` (`60 .jpg` + `28 .mp4`) to populate `code/cache/media_descriptions.json`.
- **Owned Files:**
  - `code/tools/index_media.py`, `code/cache/media_descriptions.json`
- **How to Work Efficiently:**
  - Extract video keyframes with exact `MM:SS` timestamps aligned to `video_segment_metrics.sqlite` windows.
  - Run **once** across all 88 assets and cache the structured output; never invoke expensive VLM calls 500 times during the batch run.
