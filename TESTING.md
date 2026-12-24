# Testing

All results below are from actual runs on 2026-12-24 (Python 3.12.3, Linux).
Standard library only — no packages to install.

## Unit tests

```bash
python3 -m unittest discover -s tests -v
```

Result: **30 tests, OK** (`Ran 30 tests in 0.086s`).

Coverage areas:

- **Templates** — rendering, `{{first_name}}` derivation, unknown variables
  (blank vs strict error), list variables.
- **Conditions** — every operator, case-insensitive string match, numeric
  string coercion, workflow entry conditions skipping a lead.
- **Scoring** — points summed and clamped to 100, hot/warm/cold thresholds,
  reasons, `score_adjust` re-grading mid-workflow.
- **Deduplication** — phone normalisation (`0300-…` = `+92 300 …` =
  `0092300…`), email case-insensitivity, window expiry, disabled mode,
  duplicates receiving no messages/CRM row.
- **Quiet hours** — overnight (22:00–08:00) and same-day windows, boundary
  times (08:00 allowed, 21:59 allowed), next-allowed-time across midnight,
  customer deferral, owner alert allowed vs deferred.
- **Engine** — wait + follow-up sequence timing on the simulated clock,
  condition branching, `when` skipping, CRM CSV generation, naive
  `created_at` read as Asia/Karachi, `--now` fallback, empty lead list.
- **Validation** — both bundled examples valid; a deliberately broken
  workflow reports name/timezone/trigger/quiet-hours/unknown-action/
  unknown-template-variable/wait/duplicate-step-id errors together.
- **Examples + CLI end to end** — clinic run over the sample leads
  (5 total, 1 duplicate, 4 processed, 1 owner alert, quiet-hours deferrals,
  4 CRM rows); agency branching (hot lead qualified + `call-today` tag);
  `validate`/`run` exit codes; output files written; CSV lead loading;
  `python3 -m leadflow actions` entry point.

Two bugs were found and fixed while testing: the `in` operator was
case-sensitive while `eq` was not, and the summary counted skipped owner
alerts (plus CRM tag lists now export as `hot; call-today` instead of a
Python list repr).

## Smoke tests (CLI)

```bash
python3 -m leadflow validate examples/clinic-leads.json
# OK: Clinic Lead Follow-Up — 6 steps, timezone Asia/Karachi

python3 -m leadflow validate examples/agency-leads.json
# OK: Agency Lead Follow-Up — 5 steps, timezone Asia/Karachi

python3 -m leadflow simulate examples/clinic-leads.json --leads examples/sample-leads.json
# Workflow: Clinic Lead Follow-Up  (timezone: Asia/Karachi)
# Leads: 5 total | 4 processed | 1 duplicates | 0 skipped (conditions)
# Scores: 2 hot / 2 warm / 1 cold | average 60.0
# Messages: 14 executed | 2 deferred by quiet hours | 1 owner alerts | 4 CRM rows
# ... per-lead timeline: L002 (23:40) deferred to 08:00, L003 duplicate of L001

python3 -m leadflow run examples/agency-leads.json --leads examples/sample-leads.json --out out/
# writes out/execution-log.json, out/report.txt, out/crm-export.csv
# CRM header: id,name,company,email,phone,source,service_interest,budget,
#             score,grade,status,tags,exported_at
```

A grep for `api_key`/`secret`/`password`/`token` across code, examples and
docs found no secrets (only the phrase "no API keys" in prose).
