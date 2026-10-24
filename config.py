# config.py
# The ONLY place the allowed values live. Every other file imports from here.
# All values are lowercase snake_case so tags, gold labels and prompts match exactly.

ALLOWED_DOMAINS = ["banking", "airline", "retail"]

ALLOWED_OUTCOMES = ["resolved", "escalated", "looped", "dropped"]

ALLOWED_FAILURE_TYPES = [
    "misunderstood_intent",   # the agent got the request wrong
    "wrong_answer",           # wrong or made-up information
    "repeat_loop",            # the agent repeated itself or went in circles
    "failed_handoff",         # escalation to a human was missing, late or broken
    "skipped_required_step",  # for example no identity check or no confirmation
    "system_error",           # a tool, lookup or speech-recognition failure
    "user_dropped",           # the user gave up before the issue was solved
    "no_failure",             # the call went fine
]

ALLOWED_FAILURE_STAGES = [
    "greeting",
    "identity_check",
    "understanding_request",
    "resolution",
    "handoff",
    "closing",
]

ALLOWED_ROOT_CAUSES = [
    "unclear_instructions",
    "missing_knowledge",
    "bad_intent_detection",
    "tool_or_system_failure",
    "no_fallback_path",
    "speech_recognition_error",
    "policy_gap",
    "none",
]

ALLOWED_SEVERITIES = ["low", "medium", "high"]

# Status of the tagging attempt for one call (not a support-ticket status).
ALLOWED_TAG_STATUS = ["ok", "failed"]

# Table and column names, so setup_db.py, tag_calls.py and main.py agree.
SCHEMA = {
    "raw_calls": ["call_id", "domain", "outcome", "call_date", "transcript"],  # call_date is text: YYYY-MM-DD
    "tags": ["call_id", "failure_type", "failure_stage", "root_cause", "severity",
             "status", "model_name", "tagged_at"],
    "gold_labels": ["call_id", "failure_type", "failure_stage", "root_cause", "severity", "labeled_at"],
    "qa_log": ["question", "answer", "asked_at"],
}