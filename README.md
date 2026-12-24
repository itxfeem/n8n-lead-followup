# Lead Follow-Up Workflow Engine

[![License: MIT](https://img.shields.io/github/license/itxfeem/n8n-lead-followup)](LICENSE) [![Tests](https://img.shields.io/badge/tests-passing-brightgreen)](#) [![Release](https://img.shields.io/github/v/release/itxfeem/n8n-lead-followup)](https://github.com/itxfeem/n8n-lead-followup/releases)

A local, **n8n-style automation engine for lead follow-up** — written in pure
Python 3 (standard library only, no API keys, nothing to install). Define a
workflow in JSON — trigger → conditions → actions — and simulate exactly what
would happen to each lead: instant reply, waits, a follow-up sequence, owner
alerts, and a CRM sheet export (CSV), all on a deterministic simulated clock.

Built by **Faheem** ([@itxfeem](https://github.com/itxfeem)), Lahore — n8n
automation and lead follow-up systems for small businesses.

> **Honest labelling:** this is a portfolio/showcase project. It is a local
> simulator/engine: messages are rendered and logged with the time they
> *would* be sent, but nothing is actually delivered — there are no WhatsApp,
> email, or n8n connections in this repo. The point is to design, validate and
> test a follow-up workflow (scoring, deduplication, quiet hours, timing)
> before recreating it in n8n or wiring it to real channels. Sample leads are
> fictional.

## Why

Small businesses lose leads because follow-up is slow and inconsistent. The
fix is a workflow: reply instantly, alert the owner about hot leads, follow up
on a schedule, never message customers at 2 a.m., and don't message the same
person twice because they submitted the form twice. This engine lets you model
and verify that workflow in seconds, for free, before paying for any tool.

## Features

- **Workflows in JSON** — trigger (`lead_created`, `webhook`, `form_submit`,
  `manual`, `lead_updated`), entry conditions, and an ordered step list.
- **Actions:** `instant_reply`, `wait` (minutes/hours/days),
  `follow_up`, `follow_up_sequence` (multi-touch with per-touch delays and
  channels), `owner_alert`, `crm_export` (CSV), `tag_lead`, `update_status`,
  `score_adjust`, and `condition` branching (`then`/`else`). Any step can have
  a `when` condition.
- **Lead scoring** — rule-based points (budget, keywords, source, company…)
  clamped to 0–100, graded hot/warm/cold with configurable thresholds and
  human-readable reasons.
- **Deduplication** — matches on email (case-insensitive) and phone
  (format-insensitive: `0300-1234567` = `+92 300 1234567` = `00923001234567`)
  within a configurable time window; duplicates get no messages.
- **Quiet hours & timezone** — customer messages landing in quiet hours
  (default 22:00–08:00, `Asia/Karachi`) are deferred to the next allowed
  time; owner alerts can be allowed through or deferred too.
- **Template variables** — `{{first_name}}`, `{{service_interest}}`,
  `{{score}}`, `{{business_name}}`, plus your own workflow variables.
  Validation rejects unknown variables before you run.
- **Simulator + execution log/report** — per-lead timeline with rendered
  messages and timestamps, summary counts, and machine-readable JSON log.
- **CLI** — `validate`, `simulate`, `run`, `actions`. Leads can be JSON or CSV.
- **Zero dependencies** — Python 3.10+ standard library only.

## Quick start

```bash
git clone https://github.com/itxfeem/n8n-lead-followup.git
cd n8n-lead-followup

# Check a workflow definition
python3 -m leadflow validate examples/clinic-leads.json

# Simulate it against the sample leads (prints the timeline, writes nothing)
python3 -m leadflow simulate examples/clinic-leads.json --leads examples/sample-leads.json

# Run the agency workflow and write outputs to out/
python3 -m leadflow run examples/agency-leads.json --leads examples/sample-leads.json --out out/
# -> out/execution-log.json, out/report.txt, out/crm-export.csv

python3 -m leadflow actions   # list supported action types
```

Optionally `pip install -e .` gives you a `leadflow` command. Tests:

```bash
python3 -m unittest discover -s tests -v
```

## Example output

Real output from the clinic example (trimmed). Note L002 arriving at 23:40 —
the instant reply is deferred to 08:00 — and L003 being recognised as a
duplicate of L001:

```text
Workflow: Clinic Lead Follow-Up  (timezone: Asia/Karachi)
Leads: 5 total | 4 processed | 1 duplicates | 0 skipped (conditions)
Scores: 2 hot / 2 warm / 1 cold | average 60.0
Messages: 14 executed | 2 deferred by quiet hours | 1 owner alerts | 4 CRM rows

Lead L001 — Ayesha Khan [score 100 hot, status contacted]
  2026-12-24T10:15+05:00  trigger            executed — form_submit score=100 grade=hot
  2026-12-24T10:15+05:00  instant_reply      executed via whatsapp
      "Assalam-o-Alaikum Ayesha, thank you for contacting City Care Clinic. We
       received your enquiry about dental checkup and will confirm your
       appointment slot shortly."
  2026-12-24T10:15+05:00  owner_alert        executed via whatsapp
      "Hot clinic lead: Ayesha Khan (0300-1234567) wants dental checkup. Score 100..."
  ...

Lead L002 — Bilal Ahmed [score 20 cold, status contacted]
  2026-12-25T08:00+05:00  instant_reply      deferred via whatsapp — quiet hours;
                          scheduled for 2026-12-25T08:00+05:00
  ...

Lead L003 — Ayesha Khan [score 100 hot, status duplicate]
  2026-12-24T11:02+05:00  deduplication      skipped — duplicate of lead L001
                          within window; no messages sent
```

## Workflow format

```json
{
  "name": "Clinic Lead Follow-Up",
  "timezone": "Asia/Karachi",
  "variables": { "business_name": "City Care Clinic", "owner_name": "Dr. Ahmed" },
  "trigger": { "type": "form_submit", "source": "website" },
  "quiet_hours": { "start": "22:00", "end": "08:00", "allow_owner_alert": true },
  "conditions": [{ "field": "phone", "operator": "exists" }],
  "deduplication": { "key_fields": ["email", "phone"], "window_hours": 72 },
  "scoring": {
    "thresholds": { "hot": 70, "warm": 40 },
    "rules": [
      { "field": "message", "operator": "contains", "value": "urgent",
        "points": 25, "reason": "urgent case" },
      { "field": "budget", "operator": "gte", "value": 5000,
        "points": 20, "reason": "budget >= PKR 5,000" }
    ]
  },
  "steps": [
    { "type": "instant_reply", "channel": "whatsapp",
      "template": "Assalam-o-Alaikum {{first_name}}, thank you for contacting {{business_name}}..." },
    { "type": "owner_alert", "channel": "whatsapp",
      "when": [{ "field": "grade", "operator": "eq", "value": "hot" }],
      "template": "Hot lead: {{name}} ({{phone}}), score {{score}}" },
    { "type": "follow_up_sequence", "steps": [
      { "hours": 4, "channel": "whatsapp", "template": "Hi {{first_name}}, just checking..." },
      { "days": 1, "channel": "whatsapp", "template": "Reply YES and we will reserve a slot." }
    ]},
    { "type": "crm_export", "format": "csv",
      "fields": ["id", "name", "phone", "score", "grade", "status"] }
  ]
}
```

**Condition operators:** `eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `contains`,
`in`, `exists`, `not_exists` (string comparisons are case-insensitive;
numeric strings compare numerically).

**Channels** (labels in the log): `whatsapp`, `email`, `sms`, `call_task`,
`internal`.

**Lead fields:** `id`, `name`, `email`, `phone`, `source`,
`service_interest`, `budget`, `message`, `city`, `company`, `created_at`
(ISO format; naive values are read in the workflow timezone), plus any extra
fields you use in conditions/templates. `{{first_name}}`, `{{score}}`,
`{{grade}}`, `{{status}}` and `{{tags}}` are provided automatically.

Two complete examples are included:

- [`examples/clinic-leads.json`](examples/clinic-leads.json) — clinic
  appointment enquiries: instant WhatsApp reply, hot-lead owner alert,
  4h / 1d / 3d follow-ups, CRM export.
- [`examples/agency-leads.json`](examples/agency-leads.json) — digital agency:
  instant email reply, budget-based branching (hot → owner alert + call-today
  tag; else nurture), follow-up sequence, CRM export. Owner alerts are also
  held during quiet hours here.

## Project structure

```text
leadflow/
  core.py     templates, conditions, scoring, dedup, quiet hours, validation
  engine.py   simulated-clock execution, execution log, report, CRM CSV
  cli.py      validate / simulate / run / actions
examples/     clinic + agency workflows, fictional sample leads
tests/        unittest suite (30 tests)
```

## Roadmap

- Export a workflow as an importable n8n workflow JSON.
- Real channel adapters (WhatsApp Business API, SMTP) behind the same step
  interface, with credentials via environment variables.
- Reply detection: stop the follow-up sequence when a lead replies.
- A small web UI for editing workflows and viewing timelines.
- Google Sheets export alongside CSV.

## License

MIT © Faheem — see [LICENSE](LICENSE).
