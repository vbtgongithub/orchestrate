# Evaluation Report

- **Requests:** `dataset/sample_marketing_requests.csv` (37 cases)
- **Evaluated Output:** `sample_pred.csv`
- **Mode:** Deterministic-Only
- **Overall Pass Rate:** **37/37 (100.0%)** (0 failed)

## Output Contract File Checks

- Header match: PASS
- Line endings LF-only: PASS
- Case coverage: 37/37 present

## Per-Case Verdicts

| Case ID | Verdict | Evidence | Decision | Reasoning (Judge) | Steps / Notes |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `case_01` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=21 / decision: WARN ab-test_01 lists arms ['A: Boston video control (arm_01; delivery_01; ad_13; scope_110)', 'B: Boston text treatment (arm_02; delivery_02; ad_12; scope_110)'] not recorded in the test |
| `case_02` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=5 |
| `case_03` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=45 |
| `case_04` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=21 |
| `case_05` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=36 |
| `case_06` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=5 |
| `case_07` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=7 |
| `case_08` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=21 |
| `case_09` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=8 |
| `case_10` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=5 |
| `case_11` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=10 |
| `case_12` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=10 |
| `case_13` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=23 |
| `case_14` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=13 |
| `case_15` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=27 |
| `case_16` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=24 |
| `case_17` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=33 |
| `case_18` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=13 |
| `case_19` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=18 |
| `case_20` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=30 |
| `case_21` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=28 |
| `case_22` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=10 |
| `case_23` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=20 |
| `case_24` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=22 |
| `case_25` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=18 |
| `case_26` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=25 |
| `case_27` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=22 |
| `case_28` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=30 |
| `case_29` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=9 |
| `case_30` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=33 |
| `case_31` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=30 |
| `case_32` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=6 |
| `case_33` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=12 |
| `case_34` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=9 |
| `case_35` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=13 |
| `case_636` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=12 |
| `case_637` | **PASS** | PASS | PASS | SKIP | steps: inspect_creative, load_brief, query_ab_tests, query_case_performance, evidence_refs=15 |
