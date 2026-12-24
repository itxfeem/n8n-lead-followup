"""Workflow execution engine with a deterministic simulated clock.

Nothing is actually sent: instant replies, follow-ups and owner alerts are
rendered and recorded in an execution log with the time they *would* go out.
That makes the whole flow testable locally with no API keys — the same
workflow JSON can later be recreated in n8n (or wired to real channels).
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .core import (
    WorkflowError, evaluate_conditions, find_duplicates, is_quiet_hours,
    lead_context, next_allowed_time, render_template, score_lead,
    validate_workflow, _parse_dt, _wait_minutes,
)

CUSTOMER_ACTIONS = {"instant_reply", "follow_up"}


class _LeadRun:
    def __init__(self, workflow, lead, tz, start):
        self.workflow = workflow
        self.lead = dict(lead)
        self.tz = tz
        self.clock = start
        self.score, self.grade, self.reasons = score_lead(lead, workflow.get("scoring"))
        self.status = lead.get("status", "new")
        self.tags = list(lead.get("tags", []) or [])
        self.events: list[dict] = []
        self.crm_rows: list[dict] = []

    def ctx(self):
        return lead_context(self.lead, self.workflow, self.score, self.grade, self.status, self.tags)

    def log(self, action, status, detail="", channel=None, message=None, at=None):
        event = {
            "at": (at or self.clock).isoformat(timespec="minutes"),
            "lead_id": self.lead.get("id"),
            "action": action,
            "status": status,
        }
        if channel:
            event["channel"] = channel
        if message:
            event["message"] = message
        if detail:
            event["detail"] = detail
        self.events.append(event)
        return event

    def send(self, action, step):
        """Render a message, deferring customer messages out of quiet hours."""
        quiet = self.workflow.get("quiet_hours")
        channel = step.get("channel", "whatsapp")
        message = render_template(step.get("template", ""), self.ctx())
        is_customer = action in CUSTOMER_ACTIONS
        owner_allowed = (quiet or {}).get("allow_owner_alert", True)
        if is_quiet_hours(self.clock, quiet) and (is_customer or not owner_allowed):
            scheduled = next_allowed_time(self.clock, quiet)
            self.log(action, "deferred", detail=f"quiet hours; scheduled for {scheduled.isoformat(timespec='minutes')}",
                     channel=channel, message=message, at=scheduled)
            self.clock = scheduled
        else:
            note = "sent during quiet hours (owner alert)" if is_quiet_hours(self.clock, quiet) else ""
            self.log(action, "executed", detail=note, channel=channel, message=message)

    def run_steps(self, steps):
        for step in steps or []:
            when = step.get("when")
            if when and not evaluate_conditions(when, self.ctx()):
                self.log(step.get("type", "?"), "skipped", detail="when-condition not met")
                continue
            stype = step["type"]
            if stype in CUSTOMER_ACTIONS or stype == "owner_alert":
                self.send(stype, step)
            elif stype == "wait":
                minutes = _wait_minutes(step)
                self.clock += timedelta(minutes=minutes)
                self.log("wait", "executed", detail=f"waited {minutes:g} minutes")
            elif stype == "follow_up_sequence":
                for item in step.get("steps", []):
                    delay = _wait_minutes(item) or 0
                    if delay:
                        self.clock += timedelta(minutes=delay)
                    self.send("follow_up", item)
            elif stype == "crm_export":
                fields = step.get("fields") or ["id", "name", "email", "phone", "source",
                                                 "service_interest", "budget", "score", "grade", "status"]
                ctx = self.ctx()
                row = {f: ("; ".join(map(str, ctx[f])) if isinstance(ctx.get(f), (list, tuple))
                           else ctx.get(f, "")) for f in fields}
                row["exported_at"] = self.clock.isoformat(timespec="minutes")
                self.crm_rows.append(row)
                self.log("crm_export", "executed", detail=f"row queued for CSV ({len(fields)} fields)")
            elif stype == "tag_lead":
                for tag in step.get("tags", []):
                    if tag not in self.tags:
                        self.tags.append(tag)
                self.log("tag_lead", "executed", detail=f"tags: {', '.join(self.tags)}")
            elif stype == "update_status":
                self.status = step["status"]
                self.log("update_status", "executed", detail=f"status -> {self.status}")
            elif stype == "score_adjust":
                self.score = max(0, min(100, self.score + int(step["points"])))
                thresholds = (self.workflow.get("scoring") or {}).get("thresholds", {})
                self.grade = "hot" if self.score >= thresholds.get("hot", 70) else \
                    "warm" if self.score >= thresholds.get("warm", 40) else "cold"
                self.log("score_adjust", "executed",
                         detail=f"{step['points']:+} -> score {self.score} ({self.grade})"
                                + (f"; {step['reason']}" if step.get("reason") else ""))
            elif stype == "condition":
                branch = "then" if evaluate_conditions(step.get("conditions", []), self.ctx()) else "else"
                self.log("condition", "executed", detail=f"branch: {branch}")
                self.run_steps(step.get(branch) or [])


def run_workflow(workflow: dict, leads: list[dict], now: datetime | None = None) -> dict:
    """Run/simulate a workflow over leads. Raises WorkflowError if invalid."""
    errors = validate_workflow(workflow)
    if errors:
        raise WorkflowError("invalid workflow:\n- " + "\n- ".join(errors))
    tz = ZoneInfo(workflow.get("timezone", "Asia/Karachi"))
    duplicates = find_duplicates(leads, workflow.get("deduplication"), tz)
    results, flat_log, crm_rows = [], [], []

    for idx, lead in enumerate(leads):
        start = _parse_dt(lead.get("created_at"), tz) or now or datetime.now(tz)
        if start.tzinfo is None:
            start = start.replace(tzinfo=tz)
        run = _LeadRun(workflow, lead, tz, start.astimezone(tz))

        if idx in duplicates:
            run.status = "duplicate"
            run.log("deduplication", "skipped",
                    detail=f"duplicate of lead {duplicates[idx]} within window; no messages sent")
        elif not evaluate_conditions(workflow.get("conditions", []), run.ctx()):
            run.status = "skipped"
            run.log("trigger_conditions", "skipped", detail="workflow conditions not met")
        else:
            run.log("trigger", "executed",
                    detail=f"{(workflow.get('trigger') or {}).get('type', 'lead_created')} "
                           f"score={run.score} grade={run.grade}")
            run.run_steps(workflow.get("steps", []))

        results.append({
            "lead_id": lead.get("id"), "name": lead.get("name"),
            "score": run.score, "grade": run.grade, "score_reasons": run.reasons,
            "status": run.status, "tags": run.tags,
            "duplicate_of": duplicates.get(idx),
            "events": run.events,
        })
        flat_log.extend(run.events)
        crm_rows.extend(run.crm_rows)

    def count(action=None, status=None):
        return sum(1 for e in flat_log
                   if (action is None or e["action"] == action)
                   and (status is None or e["status"] == status))

    scores = [r["score"] for r in results]
    summary = {
        "total_leads": len(leads),
        "processed": sum(1 for r in results if r["status"] not in ("duplicate", "skipped")),
        "duplicates": len(duplicates),
        "skipped_conditions": sum(1 for r in results if r["status"] == "skipped"),
        "messages_executed": count("instant_reply", "executed") + count("follow_up", "executed"),
        "messages_deferred_quiet_hours": count(status="deferred"),
        "owner_alerts": count("owner_alert", "executed") + count("owner_alert", "deferred"),
        "crm_rows_exported": len(crm_rows),
        "hot": sum(1 for r in results if r["grade"] == "hot"),
        "warm": sum(1 for r in results if r["grade"] == "warm"),
        "cold": sum(1 for r in results if r["grade"] == "cold"),
        "average_score": round(sum(scores) / len(scores), 1) if scores else 0,
    }
    return {
        "workflow": workflow.get("name"),
        "timezone": str(tz),
        "summary": summary,
        "leads": results,
        "log": flat_log,
        "crm_rows": crm_rows,
    }


def crm_csv(crm_rows: list[dict]) -> str:
    if not crm_rows:
        return ""
    fieldnames: list[str] = []
    for row in crm_rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(crm_rows)
    return buf.getvalue()


def format_report(result: dict) -> str:
    s = result["summary"]
    lines = [
        f"Workflow: {result['workflow']}  (timezone: {result['timezone']})",
        f"Leads: {s['total_leads']} total | {s['processed']} processed | "
        f"{s['duplicates']} duplicates | {s['skipped_conditions']} skipped (conditions)",
        f"Scores: {s['hot']} hot / {s['warm']} warm / {s['cold']} cold | average {s['average_score']}",
        f"Messages: {s['messages_executed']} executed | "
        f"{s['messages_deferred_quiet_hours']} deferred by quiet hours | "
        f"{s['owner_alerts']} owner alerts | {s['crm_rows_exported']} CRM rows",
        "",
    ]
    for lead in result["leads"]:
        lines.append(f"Lead {lead['lead_id']} — {lead['name']} "
                     f"[score {lead['score']} {lead['grade']}, status {lead['status']}]")
        for e in lead["events"]:
            line = f"  {e['at']}  {e['action']:<18} {e['status']}"
            if e.get("channel"):
                line += f" via {e['channel']}"
            if e.get("detail"):
                line += f" — {e['detail']}"
            lines.append(line)
            if e.get("message"):
                lines.append(f"      \"{e['message']}\"")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
