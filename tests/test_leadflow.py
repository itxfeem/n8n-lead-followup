import copy
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadflow import (  # noqa: E402
    WorkflowError, crm_csv, evaluate_condition, find_duplicates,
    is_quiet_hours, next_allowed_time, normalize_phone, render_template,
    run_workflow, score_lead, validate_workflow,
)
from leadflow.cli import load_leads, main  # noqa: E402
from leadflow.core import TemplateError  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PKT = ZoneInfo("Asia/Karachi")
QUIET = {"start": "22:00", "end": "08:00"}


def base_workflow(**overrides):
    wf = {
        "name": "Test", "timezone": "Asia/Karachi",
        "variables": {"business_name": "TestCo"},
        "trigger": {"type": "lead_created"},
        "quiet_hours": dict(QUIET, allow_owner_alert=True),
        "steps": [
            {"type": "instant_reply", "channel": "whatsapp",
             "template": "Hi {{first_name}} from {{business_name}} re {{service_interest}}"},
            {"type": "crm_export", "format": "csv"},
        ],
    }
    wf.update(overrides)
    return wf


def lead(**overrides):
    data = {"id": "L1", "name": "Ayesha Khan", "email": "a@example.com",
            "phone": "0300-1234567", "source": "google",
            "service_interest": "dental", "budget": 8000,
            "message": "urgent appointment",
            "created_at": "2026-12-24T10:00:00+05:00"}
    data.update(overrides)
    return data


class TestTemplates(unittest.TestCase):
    def test_render_and_first_name(self):
        result = run_workflow(base_workflow(), [lead()])
        msg = result["leads"][0]["events"][1]["message"]
        self.assertEqual(msg, "Hi Ayesha from TestCo re dental")

    def test_unknown_variable_blank_and_strict(self):
        self.assertEqual(render_template("Hi {{missing}}!", {}), "Hi !")
        with self.assertRaises(TemplateError):
            render_template("Hi {{missing}}", {}, strict=True)

    def test_list_variable(self):
        self.assertEqual(render_template("{{tags}}", {"tags": ["a", "b"]}), "a, b")


class TestConditions(unittest.TestCase):
    def test_operators(self):
        ctx = {"budget": 8000, "source": "Google", "message": "Urgent please", "tags": ["hot"]}
        self.assertTrue(evaluate_condition({"field": "budget", "operator": "gte", "value": 5000}, ctx))
        self.assertTrue(evaluate_condition({"field": "budget", "operator": "lt", "value": "9000"}, ctx))
        self.assertTrue(evaluate_condition({"field": "source", "operator": "eq", "value": "google"}, ctx))
        self.assertTrue(evaluate_condition({"field": "message", "operator": "contains", "value": "urgent"}, ctx))
        self.assertTrue(evaluate_condition({"field": "tags", "operator": "contains", "value": "hot"}, ctx))
        self.assertTrue(evaluate_condition({"field": "source", "operator": "in", "value": ["google"]}, ctx))
        self.assertTrue(evaluate_condition({"field": "missing", "operator": "not_exists"}, ctx))
        self.assertFalse(evaluate_condition({"field": "missing", "operator": "gt", "value": 1}, ctx))

    def test_workflow_conditions_skip(self):
        wf = base_workflow(conditions=[{"field": "budget", "operator": "gte", "value": 99999}])
        result = run_workflow(wf, [lead()])
        self.assertEqual(result["summary"]["skipped_conditions"], 1)
        self.assertEqual(result["summary"]["messages_executed"], 0)


class TestScoring(unittest.TestCase):
    SCORING = {"thresholds": {"hot": 70, "warm": 40}, "rules": [
        {"field": "budget", "operator": "gte", "value": 5000, "points": 50, "reason": "budget"},
        {"field": "message", "operator": "contains", "value": "urgent", "points": 60, "reason": "urgent"},
    ]}

    def test_score_clamped_and_hot(self):
        score, grade, reasons = score_lead(lead(), self.SCORING)
        self.assertEqual((score, grade), (100, "hot"))  # 110 clamped
        self.assertEqual(reasons, ["budget", "urgent"])

    def test_cold_and_warm(self):
        self.assertEqual(score_lead(lead(budget=1, message="hi"), self.SCORING)[1], "cold")
        self.assertEqual(score_lead(lead(message="hi"), self.SCORING), (50, "warm", ["budget"]))

    def test_score_adjust_regrades(self):
        wf = base_workflow(scoring=self.SCORING, steps=[
            {"type": "score_adjust", "points": -80, "reason": "no reply"},
            {"type": "instant_reply", "template": "score {{score}} {{grade}}"},
        ])
        result = run_workflow(wf, [lead()])
        self.assertEqual(result["leads"][0]["score"], 20)
        self.assertEqual(result["leads"][0]["grade"], "cold")
        self.assertIn("score 20 cold", result["leads"][0]["events"][-1]["message"])


class TestDedup(unittest.TestCase):
    def test_phone_normalisation(self):
        self.assertEqual(normalize_phone("0300-1234567"), "923001234567")
        self.assertEqual(normalize_phone("+92 300 1234567"), "923001234567")
        self.assertEqual(normalize_phone("00923001234567"), "923001234567")

    def test_duplicate_by_email_case_and_phone_format(self):
        leads = [lead(), lead(id="L2", email="A@EXAMPLE.COM", phone="other"),
                 lead(id="L3", email="x@example.com", phone="+92 300 1234567")]
        dups = find_duplicates(leads, {"window_hours": 72}, PKT)
        self.assertEqual(dups, {1: "L1", 2: "L1"})

    def test_outside_window_not_duplicate(self):
        leads = [lead(), lead(id="L2", created_at="2026-12-30T10:00:00+05:00")]
        self.assertEqual(find_duplicates(leads, {"window_hours": 72}, PKT), {})

    def test_disabled_and_engine_skips_duplicate(self):
        self.assertEqual(find_duplicates([lead(), lead(id="L2")], {"enabled": False}, PKT), {})
        result = run_workflow(base_workflow(), [lead(), lead(id="L2")])
        self.assertEqual(result["summary"]["duplicates"], 1)
        self.assertEqual(result["leads"][1]["status"], "duplicate")
        self.assertEqual(result["summary"]["crm_rows_exported"], 1)


class TestQuietHours(unittest.TestCase):
    def test_overnight_window(self):
        self.assertTrue(is_quiet_hours(datetime(2026, 12, 24, 23, 30, tzinfo=PKT), QUIET))
        self.assertTrue(is_quiet_hours(datetime(2026, 12, 24, 7, 59, tzinfo=PKT), QUIET))
        self.assertFalse(is_quiet_hours(datetime(2026, 12, 24, 8, 0, tzinfo=PKT), QUIET))
        self.assertFalse(is_quiet_hours(datetime(2026, 12, 24, 21, 59, tzinfo=PKT), QUIET))

    def test_same_day_window_and_disabled(self):
        lunch = {"start": "13:00", "end": "14:00"}
        self.assertTrue(is_quiet_hours(datetime(2026, 12, 24, 13, 30, tzinfo=PKT), lunch))
        self.assertFalse(is_quiet_hours(datetime(2026, 12, 24, 23, 0, tzinfo=PKT),
                                        dict(QUIET, enabled=False)))

    def test_next_allowed(self):
        nxt = next_allowed_time(datetime(2026, 12, 24, 23, 40, tzinfo=PKT), QUIET)
        self.assertEqual(nxt, datetime(2026, 12, 25, 8, 0, tzinfo=PKT))
        nxt = next_allowed_time(datetime(2026, 12, 24, 3, 0, tzinfo=PKT), QUIET)
        self.assertEqual(nxt, datetime(2026, 12, 24, 8, 0, tzinfo=PKT))

    def test_customer_deferred_owner_alert_allowed(self):
        wf = base_workflow(steps=[
            {"type": "instant_reply", "template": "hi {{first_name}}"},
            {"type": "owner_alert", "template": "new lead {{name}}"},
        ])
        result = run_workflow(wf, [lead(created_at="2026-12-24T23:40:00+05:00")])
        events = result["leads"][0]["events"]
        self.assertEqual(events[1]["status"], "deferred")
        self.assertTrue(events[1]["at"].startswith("2026-12-25T08:00"))
        self.assertEqual(events[2]["status"], "executed")

    def test_owner_alert_deferred_when_not_allowed(self):
        wf = base_workflow(quiet_hours=dict(QUIET, allow_owner_alert=False),
                           steps=[{"type": "owner_alert", "template": "lead {{name}}"}])
        result = run_workflow(wf, [lead(created_at="2026-12-24T23:40:00+05:00")])
        self.assertEqual(result["leads"][0]["events"][1]["status"], "deferred")


class TestEngine(unittest.TestCase):
    def test_wait_and_follow_up_sequence_timing(self):
        wf = base_workflow(steps=[
            {"type": "wait", "hours": 2},
            {"type": "follow_up_sequence", "steps": [
                {"days": 1, "template": "day later {{first_name}}"},
                {"hours": 4, "channel": "sms", "template": "again"},
            ]},
        ])
        events = run_workflow(wf, [lead()])["leads"][0]["events"]
        self.assertTrue(events[2]["at"].startswith("2026-12-25T12:00"))
        self.assertTrue(events[3]["at"].startswith("2026-12-25T16:00"))

    def test_condition_branch_and_when_skip(self):
        wf = base_workflow(steps=[
            {"type": "condition",
             "conditions": [{"field": "budget", "operator": "gte", "value": 5000}],
             "then": [{"type": "tag_lead", "tags": ["big"]}],
             "else": [{"type": "tag_lead", "tags": ["small"]}]},
            {"type": "owner_alert", "template": "x",
             "when": [{"field": "grade", "operator": "eq", "value": "hot"}]},
        ])
        result = run_workflow(wf, [lead(), lead(id="L2", email="b@e.com", phone="0321-1", budget=100)])
        self.assertEqual(result["leads"][0]["tags"], ["big"])
        self.assertEqual(result["leads"][1]["tags"], ["small"])
        self.assertEqual(result["summary"]["owner_alerts"], 0)  # both cold, skipped

    def test_crm_csv(self):
        result = run_workflow(base_workflow(), [lead()])
        text = crm_csv(result["crm_rows"])
        self.assertIn("id,name,email", text.splitlines()[0])
        self.assertIn("Ayesha Khan", text)
        self.assertEqual(crm_csv([]), "")

    def test_naive_created_at_and_now_fallback(self):
        result = run_workflow(base_workflow(), [lead(created_at="2026-12-24T10:00:00")])
        self.assertTrue(result["leads"][0]["events"][0]["at"].endswith("+05:00"))
        no_date = lead()
        del no_date["created_at"]
        result = run_workflow(base_workflow(), [no_date],
                              now=datetime(2026, 12, 24, 9, 0, tzinfo=PKT))
        self.assertTrue(result["leads"][0]["events"][0]["at"].startswith("2026-12-24T09:00"))

    def test_empty_leads(self):
        result = run_workflow(base_workflow(), [])
        self.assertEqual(result["summary"]["total_leads"], 0)
        self.assertEqual(result["summary"]["average_score"], 0)


class TestValidation(unittest.TestCase):
    def test_examples_valid(self):
        for name in ("clinic-leads.json", "agency-leads.json"):
            wf = json.loads((ROOT / "examples" / name).read_text())
            self.assertEqual(validate_workflow(wf), [], name)

    def test_errors_collected(self):
        bad = {"name": "", "timezone": "Mars/Olympus", "trigger": {"type": "nope"},
               "quiet_hours": {"start": "25:99"},
               "steps": [{"type": "teleport"}, {"type": "instant_reply", "template": "{{nope}}"},
                         {"type": "wait"}, {"id": "x", "type": "tag_lead", "tags": ["a"]},
                         {"id": "x", "type": "tag_lead", "tags": ["b"]}]}
        errors = validate_workflow(bad)
        joined = "\n".join(errors)
        for fragment in ("name", "timezone", "trigger", "quiet_hours", "unknown action",
                         "unknown template variable", "wait", "duplicate step id"):
            self.assertIn(fragment, joined)

    def test_run_invalid_raises(self):
        with self.assertRaises(WorkflowError):
            run_workflow({"steps": []}, [lead()])


class TestExamplesAndCli(unittest.TestCase):
    def setUp(self):
        self.leads = json.loads((ROOT / "examples" / "sample-leads.json").read_text())

    def test_clinic_example_end_to_end(self):
        wf = json.loads((ROOT / "examples" / "clinic-leads.json").read_text())
        result = run_workflow(wf, copy.deepcopy(self.leads))
        s = result["summary"]
        self.assertEqual((s["total_leads"], s["duplicates"], s["processed"]), (5, 1, 4))
        self.assertEqual(s["owner_alerts"], 1)          # only hot L001
        self.assertGreaterEqual(s["messages_deferred_quiet_hours"], 1)  # L002 at 23:40
        self.assertEqual(s["crm_rows_exported"], 4)

    def test_agency_example_branching(self):
        wf = json.loads((ROOT / "examples" / "agency-leads.json").read_text())
        result = run_workflow(wf, copy.deepcopy(self.leads))
        sara = next(l for l in result["leads"] if l["lead_id"] == "L004")
        self.assertEqual(sara["grade"], "hot")
        self.assertEqual(sara["status"], "qualified")
        self.assertIn("call-today", sara["tags"])

    def test_cli_validate_and_run_writes_outputs(self):
        self.assertEqual(main(["validate", str(ROOT / "examples" / "clinic-leads.json")]), 0)
        with tempfile.TemporaryDirectory() as tmp:
            code = main(["run", str(ROOT / "examples" / "clinic-leads.json"),
                         "--leads", str(ROOT / "examples" / "sample-leads.json"),
                         "--out", tmp])
            self.assertEqual(code, 0)
            for name in ("execution-log.json", "report.txt", "crm-export.csv"):
                self.assertTrue((Path(tmp) / name).exists(), name)
            log = json.loads((Path(tmp) / "execution-log.json").read_text())
            self.assertEqual(log["summary"]["duplicates"], 1)
            self.assertIn("Ayesha Khan", (Path(tmp) / "crm-export.csv").read_text())

    def test_cli_invalid_and_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text('{"name": "x", "steps": []}')
            self.assertEqual(main(["validate", str(bad)]), 1)
        self.assertEqual(main(["validate", "/nonexistent.json"]), 2)

    def test_cli_csv_leads_and_module_entrypoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "leads.csv"
            csv_path.write_text("id,name,email,phone,service_interest,budget,created_at\n"
                                "C1,Test User,t@example.com,0300-1,dental,9000,2026-12-24T10:00:00+05:00\n")
            leads = load_leads(str(csv_path))
            self.assertEqual(leads[0]["budget"], 9000)
        proc = subprocess.run([sys.executable, "-m", "leadflow", "actions"],
                              cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("instant_reply", proc.stdout)


if __name__ == "__main__":
    unittest.main()
