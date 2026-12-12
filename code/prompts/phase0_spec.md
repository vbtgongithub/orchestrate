# Phase 0 Implementation Spec (For Kiro Phase 1A & Pair/VLM Phase 1B)

## 1. Exact SQLite Schemas (`dataset/*.sqlite`)

- `case_scopes.sqlite` -> `case_scopes` (1,239 rows):
  `scope_id, case_id, country, region, audience, platform, channel, device, os, language, age_band, eligible, max_spend_usd`
  - Note: `eligible` can be `1`, `0`, or `None`. Only `eligible == 1` is bookable. `max_spend_usd == 0` means exhausted/closed.
- `ad_limits.sqlite` -> `ad_limits` (792 rows):
  `limit_id, scope_id, ad_id, max_spend_usd, remaining_capacity, effective_on, reported_on, reason`
  - Filter by `reported_on <= as_of` and `effective_on <= as_of`.
- `ads.sqlite` -> `ads` (221 rows):
  `ad_id, campaign_id, ad_copy, cta, media_path, ad_source, brand`
  - `ad_source` is `'campaign'` or `'peer'`.
- `delivery_report.sqlite` -> `delivery_report` (2,155 rows):
  `delivery_id, scope_id, delivery_date, impressions, clicks, interactions, video_starts, spend_usd, ad_id`
  - Filter by `delivery_date <= as_of`.
- `outcome_reports.sqlite` -> `outcome_reports` (4,571 rows):
  `report_id, delivery_id, event, stage, count, reported_on, settles_on, measurement_definition`
  - `stage` is `'funnel'` or `'outcome'`. Filter by `reported_on <= as_of`.
  - If `settles_on` is non-null and `settles_on > as_of`, outcome is `pending`.
- `secondary_reports.sqlite` -> `secondary_reports` (2,193 rows):
  `report_id, delivery_id, metric, numerator, denominator, window_days, reported_on, settles_on`
  - Filter by `reported_on <= as_of`.
  - If `settles_on` is non-null and `settles_on > as_of`, OR `numerator is None` or `denominator in (None, 0)`: `status = "pending"` (or `"unavailable"` if denominator is 0 and settled), `value = None`, `meets_limit = None`.
  - Otherwise: `value = round((numerator / denominator) * 100.0, 2)` (`status = "confirmed"`).
- `ab_tests.sqlite` -> `ab_tests` (210 rows):
  `comparison_id, arm_id, delivery_id, assignment_method, changed_element, held_fixed, reported_on`
  - Filter by `reported_on <= as_of`. Note: one `arm_id` can map to multiple `delivery_id`s.
- `video_segment_metrics.sqlite` -> `video_segment_metrics` (594 rows):
  `segment_report_id, delivery_id, segment_start_ms, segment_end_ms, playbacks_at_start, playbacks_at_end, cta_clicks, reported_on`
  - Filter by `reported_on <= as_of`. Format `segment_start_ms`–`segment_end_ms` as `MM:SS–MM:SS` (e.g. `00:03–00:04` or `00:04–00:07.8`).

## 2. Primary Metric Formulas

1. `cost_per_outcome`: `round(spend_usd / qualifying_outcomes, 2)` (`unit="USD"`; if `qualifying_outcomes == 0`, `value=None`, `status="unavailable"`).
2. `max_confirmed_outcomes`: `qualifying_outcomes` (`unit="count"`).
3. `net_value`: `round(qualifying_outcomes * (unit_value_usd - incentive_cost_usd) - spend_usd, 2)` (`unit="USD"`).
   - Note: `unit_value_usd` comes from `marketing_requests.csv` (`outcome_value_usd`) OR per-ad signed contribution stated in `question` text when CSV column is blank. `incentive_cost_usd` defaults to `0.0` if blank.

## 3. Required Tool Signatures for Phase 1A (`code/tools/`)

- `code/tools/db.py`: `get_connection(db_name: str) -> sqlite3.Connection` (read-only URI mode), `is_on_or_before(date_str: str | None, as_of: str) -> bool`
- `code/tools/briefs.py`: `load_brief(campaign_id: str) -> dict` (matches `campaign_id` inside `dataset/campaign_briefs/*.md`)
- `code/tools/performance.py`: `query_case_performance(case_id: str, campaign_id: str, as_of: str, request_row: dict, unit_value_overrides: dict[str, float] | None = None) -> dict`
- `code/tools/comparisons.py`: `query_ab_tests(case_id: str, as_of: str) -> list[dict]`
- `code/tools/creative.py`: `inspect_creative(ad_id: str, case_id: str | None = None, as_of: str | None = None) -> dict` (reads `ads.sqlite` + `code/cache/media_descriptions.json` + `video_segment_metrics.sqlite`)
- `code/tools/verifier.py`: `verify_plan(plan: CampaignPlan, request_row: dict, case_context: dict) -> tuple[bool, list[str]]`

## 4. Required Output for Phase 1B (`code/tools/index_media.py`)

- Scans `dataset/ads.sqlite` (`media_path` for all 88 unique files: 60 `.jpg`, 28 `.mp4`).
- Writes `code/cache/media_descriptions.json` keyed by `media_path` (e.g., `"media/starbucks/..."`), containing:
  `{"media_path": str, "media_type": "image"|"video", "ad_ids": [...], "summary": str, "on_screen_text": list[str], "cta_visual": str, "segments": [{"start_ms": int, "end_ms": int, "timestamp": str, "visual_description": str, "on_screen_text": str}]}`
