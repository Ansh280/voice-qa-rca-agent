"""Shared label rules. The model's tags and your hand labels go through the SAME checks,
so the accuracy comparison is fair."""
import config

FIELDS = ["failure_type", "failure_stage", "root_cause", "severity"]
ALLOWED = {
    "failure_type": list(config.ALLOWED_FAILURE_TYPES),
    "failure_stage": list(config.ALLOWED_FAILURE_STAGES),
    "root_cause": list(config.ALLOWED_ROOT_CAUSES),
    "severity": list(config.ALLOWED_SEVERITIES),
}

# Plain-language meaning of every allowed value. The tagger and you both work from this text.
DEFINITIONS = {
    "failure_type": {
        "misunderstood_intent": "The agent got the customer's request wrong.",
        "wrong_answer": "The agent gave wrong or made-up information.",
        "repeat_loop": "The agent repeated itself or went in circles.",
        "failed_handoff": "A transfer to a human was missing, ignored, late or broken.",
        "skipped_required_step": "A required step was skipped, for example no identity check or no confirmation.",
        "system_error": "A tool, lookup or speech-recognition problem got in the way.",
        "user_dropped": "The customer gave up and ended the call, and no more specific type above explains it.",
        "no_failure": "The call went fine.",
    },
    "failure_stage": {
        "greeting": "The opening of the call.",
        "identity_check": "Checking who the customer is.",
        "understanding_request": "The agent working out what the customer wants.",
        "resolution": "The agent doing or explaining the thing the customer asked for.",
        "handoff": "Transferring the customer to a human.",
        "closing": "Wrapping up the call. Also used when nothing went wrong.",
    },
    "root_cause": {
        "unclear_instructions": "The agent's instructions or script were unclear or incomplete.",
        "missing_knowledge": "The agent did not have the information it needed.",
        "bad_intent_detection": "The agent could not tell what the customer was asking for.",
        "tool_or_system_failure": "A tool, API or system the agent depends on failed.",
        "no_fallback_path": "The agent had no way out when it got stuck, for example no route to a human.",
        "speech_recognition_error": "The agent misheard the customer.",
        "policy_gap": "A rule or required step was missing or not followed.",
        "none": "Nothing went wrong.",
    },
    "severity": {
        "low": "Minor annoyance. The issue still got solved.",
        "medium": "The issue took much longer, or a human had to fix it.",
        "high": "The issue was not solved, the customer dropped, or there was a compliance risk.",
    },
}


def definitions_text():
    lines = []
    for field in FIELDS:
        lines.append(f"{field}:")
        for value in ALLOWED[field]:
            lines.append(f"  - {value}: {DEFINITIONS[field].get(value, '')}")
    return "\n".join(lines)


def check_labels(raw):
    """Return (labels, None) when valid, else (None, reason).
    A 'no_failure' call is always stored as stage closing, root cause none, severity low."""
    if not isinstance(raw, dict):
        return None, "answer is not a JSON object"
    out = {}
    for field in FIELDS:
        value = raw.get(field)
        if isinstance(value, str):
            value = value.strip().lower()
        if value not in ALLOWED[field]:
            return None, f"{field}={raw.get(field)!r} is not an allowed value"
        out[field] = value
    if out["failure_type"] == "no_failure":
        out.update(failure_stage="closing", root_cause="none", severity="low")
    elif out["root_cause"] == "none":
        return None, "a failure needs a root cause other than 'none'"
    return out, None