"""Command-line interface: validate / simulate / run / actions."""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

from .core import ACTION_TYPES, WorkflowError, validate_workflow
from .engine import crm_csv, format_report, run_workflow


def _load_json(path: str):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_leads(path: str) -> list[dict]:
    """Load leads from a JSON list (or {\"leads\": [...]}) or a CSV file."""
    if path.lower().endswith(".csv"):
        with open(path, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        for row in rows:  # coerce budget to a number when possible
            try:
                row["budget"] = float(row["budget"]) if "." in str(row.get("budget", "")) else int(row["budget"])
            except (TypeError, ValueError):
                pass
        return rows
    data = _load_json(path)
    leads = data.get("leads", data) if isinstance(data, dict) else data
    if not isinstance(leads, list):
        raise WorkflowError("leads file must contain a JSON list or an object with a 'leads' list")
    return leads


def _parse_now(value: str | None):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise WorkflowError(f"--now must be ISO format, e.g. 2026-12-24T23:30, got {value!r}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="leadflow",
        description="Lead Follow-Up Workflow Engine — simulate n8n-style lead "
                    "follow-up workflows locally, no API keys needed.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="check a workflow JSON file")
    p_val.add_argument("workflow")

    for name, help_text in (("simulate", "print the timeline; writes nothing unless --out is given"),
                            ("run", "run and write execution log, report and CRM CSV to --out")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("workflow")
        p.add_argument("--leads", required=True, help="sample leads JSON or CSV file")
        p.add_argument("--out", default="out" if name == "run" else None,
                       help="output directory" + (" (default: out)" if name == "run" else ""))
        p.add_argument("--now", help="simulated start time for leads without created_at (ISO format)")
        p.add_argument("--json", action="store_true", help="print the full result as JSON")

    sub.add_parser("actions", help="list supported action types")

    args = parser.parse_args(argv)
    try:
        if args.command == "actions":
            print("\n".join(sorted(ACTION_TYPES)))
            return 0

        workflow = _load_json(args.workflow)
        if args.command == "validate":
            errors = validate_workflow(workflow)
            if errors:
                print(f"INVALID: {args.workflow}")
                for e in errors:
                    print(f"  - {e}")
                return 1
            print(f"OK: {workflow.get('name')} — {len(workflow.get('steps', []))} steps, "
                  f"timezone {workflow.get('timezone', 'Asia/Karachi')}")
            return 0

        leads = load_leads(args.leads)
        result = run_workflow(workflow, leads, now=_parse_now(args.now))
        print(json.dumps(result, indent=2) if args.json else format_report(result), end="" if not args.json else "\n")

        if args.out:
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            (out / "execution-log.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
            (out / "report.txt").write_text(format_report(result), encoding="utf-8")
            csv_text = crm_csv(result["crm_rows"])
            if csv_text:
                (out / "crm-export.csv").write_text(csv_text, encoding="utf-8")
            print(f"\nWrote {out}/execution-log.json, {out}/report.txt"
                  + (f", {out}/crm-export.csv" if csv_text else " (no CRM rows)"))
        return 0
    except (WorkflowError, FileNotFoundError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
