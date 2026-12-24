"""Lead Follow-Up Workflow Engine — local n8n-style lead automation simulator."""
from .core import (
    WorkflowError, evaluate_condition, find_duplicates, is_quiet_hours,
    next_allowed_time, normalize_phone, render_template, score_lead,
    validate_workflow,
)
from .engine import crm_csv, format_report, run_workflow

__version__ = "1.0.0"
__all__ = [
    "WorkflowError", "crm_csv", "evaluate_condition", "find_duplicates",
    "format_report", "is_quiet_hours", "next_allowed_time", "normalize_phone",
    "render_template", "run_workflow", "score_lead", "validate_workflow",
]
