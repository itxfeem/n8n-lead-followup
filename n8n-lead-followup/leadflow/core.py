"""Core primitives: templates, conditions, scoring, deduplication, quiet hours, validation.

Standard library only. No network, no API keys, no external services.
"""
from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

KNOWN_FIELDS = {
    "id", "name", "first_name", "email", "phone", "source", "service_interest",
    "budget", "message", "created_at", "city", "company", "score", "grade",
    "status", "business_name", "owner_name", "tags",
}

ACTION_TYPES = {
    "instant_reply", "wait", "follow_up", "follow_up_sequence", "owner_alert",
    "crm_export", "tag_lead", "update_status", "score_adjust", "condition",
}
TRIGGER_TYPES = {"lead_created", "webhook", "form_submit", "manual", "lead_updated"}
OPERATORS = {"eq", "ne", "gt", "gte", "lt", "lte", "contains", "in", "exists", "not_exists"}
CHANNELS = {"whatsapp", "email", "sms", "call_task", "internal"}

_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")


class TemplateError(ValueError):
    pass


class WorkflowError(ValueError):
    pass


# ---------------------------------------------------------------- templates
def template_variables(template: str) -> list[str]:
    return _VAR_RE.findall(template or "")


def render_template(template: str, context: dict, strict: bool = False) -> str:
    """Replace {{variable}} placeholders from context.

    Unknown variables become an empty string unless strict=True, in which
    case TemplateError is raised. Lists are rendered comma-separated.
    """
    def repl(match: re.Match) -> str:
        key = match.group(1)
        if key not in context or context[key] is None:
            if strict:
                raise TemplateError(f"unknown template variable: {key}")
            return ""
        value = context[key]
        if isinstance(value, (list, tuple)):
            return ", ".join(str(v) for v in value)
        return str(value)
    return _VAR_RE.sub(repl, template or "")


def lead_context(lead: dict, workflow: dict, score=None, grade=None, status=None, tags=None) -> dict:
    ctx = dict(lead)
    name = str(lead.get("name", "")).strip()
    ctx.setdefault("first_name", name.split()[0] if name else "there")
    variables = workflow.get("variables", {}) if isinstance(workflow, dict) else {}
    for k, v in variables.items():
        ctx.setdefault(k, v)
    if score is not None:
        ctx["score"] = score
    if grade is not None:
        ctx["grade"] = grade
    if status is not None:
        ctx["status"] = status
    if tags is not None:
        ctx["tags"] = tags
    return ctx


# ---------------------------------------------------------------- conditions
def _coerce_pair(actual, expected):
    """Coerce to float when both look numeric, so '50000' >= 30000 works."""
    try:
        return float(actual), float(expected)
    except (TypeError, ValueError):
        return actual, expected


def evaluate_condition(condition: dict, context: dict) -> bool:
    field = condition.get("field")
    op = condition.get("operator", "eq")
    expected = condition.get("value")
    actual = context.get(field)
    if op == "exists":
        return actual is not None and actual != ""
    if op == "not_exists":
        return actual is None or actual == ""
    if actual is None:
        return False
    if op == "contains":
        if isinstance(actual, (list, tuple)):
            return expected in actual
        return str(expected).lower() in str(actual).lower()
    if op == "in":
        if not isinstance(expected, (list, tuple)):
            return False
        return actual in expected or str(actual).lower() in [str(e).lower() for e in expected]
    a, e = _coerce_pair(actual, expected)
    if op == "eq":
        return a == e or str(actual).lower() == str(expected).lower()
    if op == "ne":
        return not (a == e or str(actual).lower() == str(expected).lower())
    try:
        if op == "gt":
            return a > e
        if op == "gte":
            return a >= e
        if op == "lt":
            return a < e
        if op == "lte":
            return a <= e
    except TypeError:
        return False
    raise WorkflowError(f"unknown operator: {op}")


def evaluate_conditions(conditions, context: dict) -> bool:
    """All conditions must pass (AND). Empty list passes."""
    return all(evaluate_condition(c, context) for c in (conditions or []))


# ---------------------------------------------------------------- scoring
def score_lead(lead: dict, scoring: dict | None) -> tuple[int, str, list[str]]:
    scoring = scoring or {}
    total = 0
    reasons: list[str] = []
    ctx = dict(lead)
    for rule in scoring.get("rules", []):
        try:
            matched = evaluate_condition(rule, ctx)
        except WorkflowError:
            matched = False
        if matched:
            points = rule.get("points", 0)
            total += points
            reasons.append(rule.get("reason") or f"{rule.get('field')} {rule.get('operator')} {rule.get('value')} ({points:+})")
    score = max(0, min(100, int(round(total))))
    thresholds = scoring.get("thresholds", {})
    hot = thresholds.get("hot", 70)
    warm = thresholds.get("warm", 40)
    grade = "hot" if score >= hot else "warm" if score >= warm else "cold"
    return score, grade, reasons


# ---------------------------------------------------------------- dedup
def normalize_email(email) -> str:
    return str(email or "").strip().lower()


def normalize_phone(phone) -> str:
    """Digits only; Pakistani local 03xx… becomes 923xx… so formats match."""
    digits = re.sub(r"\D", "", str(phone or ""))
    if digits.startswith("0092"):
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 11:
        digits = "92" + digits[1:]
    return digits


def _parse_dt(value, tz: ZoneInfo):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def find_duplicates(leads: list[dict], config: dict | None, tz: ZoneInfo) -> dict:
    """Return {lead_index: original_lead_id} for duplicates within the window.

    A lead is a duplicate when any configured key field (email/phone by
    default) matches an earlier lead and their created_at values are within
    window_hours (when both timestamps are known).
    """
    config = config or {}
    if config.get("enabled", True) is False:
        return {}
    key_fields = config.get("key_fields", ["email", "phone"])
    window = timedelta(hours=config.get("window_hours", 72))
    seen: dict[tuple, tuple[int, object, object]] = {}  # key -> (index, id, dt)
    duplicates: dict[int, object] = {}
    for idx, lead in enumerate(leads):
        dt = _parse_dt(lead.get("created_at"), tz)
        keys = []
        for field in key_fields:
            raw = lead.get(field)
            if not raw:
                continue
            norm = normalize_email(raw) if field == "email" else \
                normalize_phone(raw) if field == "phone" else str(raw).strip().lower()
            if norm:
                keys.append((field, norm))
        original = None
        for key in keys:
            if key in seen:
                _, orig_id, orig_dt = seen[key]
                if dt is None or orig_dt is None or abs(dt - orig_dt) <= window:
                    original = orig_id
                    break
        if original is not None:
            duplicates[idx] = original
        else:
            for key in keys:
                seen.setdefault(key, (idx, lead.get("id", idx), dt))
    return duplicates


# ---------------------------------------------------------------- quiet hours
def parse_hhmm(value: str) -> time:
    parts = str(value).split(":")
    if len(parts) != 2:
        raise WorkflowError(f"invalid time {value!r}, expected HH:MM")
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise WorkflowError(f"invalid time {value!r}")
    return time(h, m)


def is_quiet_hours(dt: datetime, quiet: dict | None) -> bool:
    if not quiet or quiet.get("enabled", True) is False:
        return False
    start, end = parse_hhmm(quiet.get("start", "22:00")), parse_hhmm(quiet.get("end", "08:00"))
    if start == end:
        return False
    t = dt.timetz().replace(tzinfo=None)
    if start < end:          # e.g. 13:00–14:00 same day
        return start <= t < end
    return t >= start or t < end   # overnight, e.g. 22:00–08:00


def next_allowed_time(dt: datetime, quiet: dict | None) -> datetime:
    """Earliest datetime >= dt outside quiet hours."""
    if not is_quiet_hours(dt, quiet):
        return dt
    end = parse_hhmm((quiet or {}).get("end", "08:00"))
    candidate = dt.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    if candidate <= dt:
        candidate += timedelta(days=1)
    return candidate


# ---------------------------------------------------------------- validation
def _validate_steps(steps, errors: list[str], path: str, known_vars: set):
    if not isinstance(steps, list) or not steps:
        errors.append(f"{path}: must be a non-empty list of steps")
        return
    seen_ids = set()
    for i, step in enumerate(steps):
        where = f"{path}[{i}]"
        if not isinstance(step, dict):
            errors.append(f"{where}: step must be an object")
            continue
        sid = step.get("id")
        if sid:
            if sid in seen_ids:
                errors.append(f"{where}: duplicate step id {sid!r}")
            seen_ids.add(sid)
        stype = step.get("type")
        if stype not in ACTION_TYPES:
            errors.append(f"{where}: unknown action type {stype!r} (allowed: {sorted(ACTION_TYPES)})")
            continue
        if stype in ("instant_reply", "follow_up", "owner_alert"):
            if not str(step.get("template", "")).strip():
                errors.append(f"{where} ({stype}): template is required")
            channel = step.get("channel", "whatsapp")
            if channel not in CHANNELS:
                errors.append(f"{where} ({stype}): unknown channel {channel!r}")
            for var in template_variables(step.get("template", "")):
                if var not in known_vars:
                    errors.append(f"{where} ({stype}): unknown template variable {{{{{var}}}}}")
        if stype == "wait":
            total = _wait_minutes(step)
            if total is None or total <= 0:
                errors.append(f"{where} (wait): give a positive minutes/hours/days or duration_minutes")
        if stype == "follow_up_sequence":
            seq = step.get("steps")
            if not isinstance(seq, list) or not seq:
                errors.append(f"{where} (follow_up_sequence): steps must be a non-empty list")
            else:
                for j, item in enumerate(seq):
                    if not str(item.get("template", "")).strip():
                        errors.append(f"{where}.steps[{j}]: template is required")
                    if item.get("channel", "whatsapp") not in CHANNELS:
                        errors.append(f"{where}.steps[{j}]: unknown channel {item.get('channel')!r}")
                    for var in template_variables(item.get("template", "")):
                        if var not in known_vars:
                            errors.append(f"{where}.steps[{j}]: unknown template variable {{{{{var}}}}}")
        if stype == "crm_export" and step.get("format", "csv") != "csv":
            errors.append(f"{where} (crm_export): only format 'csv' is supported")
        if stype == "tag_lead" and not step.get("tags"):
            errors.append(f"{where} (tag_lead): tags list is required")
        if stype == "update_status" and not step.get("status"):
            errors.append(f"{where} (update_status): status is required")
        if stype == "score_adjust" and not isinstance(step.get("points"), (int, float)):
            errors.append(f"{where} (score_adjust): numeric points is required")
        if stype == "condition":
            for c in step.get("conditions", []):
                _validate_condition(c, errors, where)
            if step.get("then"):
                _validate_steps(step["then"], errors, f"{where}.then", known_vars)
            if step.get("else"):
                _validate_steps(step["else"], errors, f"{where}.else", known_vars)
            if not step.get("then") and not step.get("else"):
                errors.append(f"{where} (condition): needs a 'then' and/or 'else' step list")
        for c in step.get("when", []) or []:
            _validate_condition(c, errors, where)


def _validate_condition(cond, errors, where):
    if not isinstance(cond, dict) or not cond.get("field"):
        errors.append(f"{where}: condition needs a field")
        return
    if cond.get("operator", "eq") not in OPERATORS:
        errors.append(f"{where}: unknown operator {cond.get('operator')!r}")


def _wait_minutes(step: dict):
    if isinstance(step.get("duration_minutes"), (int, float)):
        return step["duration_minutes"]
    total = 0
    found = False
    for key, factor in (("minutes", 1), ("hours", 60), ("days", 1440)):
        if isinstance(step.get(key), (int, float)):
            total += step[key] * factor
            found = True
    return total if found else None


def validate_workflow(workflow) -> list[str]:
    """Return a list of human-readable errors; empty means valid."""
    errors: list[str] = []
    if not isinstance(workflow, dict):
        return ["workflow must be a JSON object"]
    if not str(workflow.get("name", "")).strip():
        errors.append("name: required")
    tz_name = workflow.get("timezone", "Asia/Karachi")
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        errors.append(f"timezone: unknown timezone {tz_name!r}")
    trigger = workflow.get("trigger", {})
    if not isinstance(trigger, dict) or trigger.get("type", "lead_created") not in TRIGGER_TYPES:
        errors.append(f"trigger.type: must be one of {sorted(TRIGGER_TYPES)}")
    quiet = workflow.get("quiet_hours")
    if quiet is not None:
        if not isinstance(quiet, dict):
            errors.append("quiet_hours: must be an object")
        else:
            for key in ("start", "end"):
                if key in quiet:
                    try:
                        parse_hhmm(quiet[key])
                    except (WorkflowError, ValueError):
                        errors.append(f"quiet_hours.{key}: expected HH:MM, got {quiet[key]!r}")
    for c in workflow.get("conditions", []) or []:
        _validate_condition(c, errors, "conditions")
    scoring = workflow.get("scoring", {}) or {}
    for i, rule in enumerate(scoring.get("rules", [])):
        _validate_condition(rule, errors, f"scoring.rules[{i}]")
        if not isinstance(rule.get("points"), (int, float)):
            errors.append(f"scoring.rules[{i}]: numeric points is required")
    thresholds = scoring.get("thresholds", {}) or {}
    if thresholds.get("warm", 40) > thresholds.get("hot", 70):
        errors.append("scoring.thresholds: warm must be <= hot")
    dedup = workflow.get("deduplication", {}) or {}
    if dedup.get("window_hours", 72) < 0:
        errors.append("deduplication.window_hours: must be >= 0")
    known_vars = KNOWN_FIELDS | set((workflow.get("variables") or {}).keys())
    _validate_steps(workflow.get("steps"), errors, "steps", known_vars)
    return errors
