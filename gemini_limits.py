"""Helpers for Google's free-tier limits, shared by generate_data.py and tag_calls.py.

A per-DAY limit (for example 20 requests per day per model) cannot be fixed by retrying in seconds,
so the scripts stop at once and say how long Google asks you to wait."""
import re


def is_daily_quota(e):
    return getattr(e, "code", None) == 429 and "PerDay" in str(e)


def daily_quota_message(e):
    m = re.search(r"retryDelay['\"]?:\s*['\"]?(\d+)s", str(e))
    wait = f" Google says to retry in about {int(m.group(1)) / 3600:.0f} hours." if m else ""
    return ("The free DAILY request limit for this model is used up." + wait +
            " Saved work is safe. Run again after the reset. A new API key in the same project will NOT help. "
            "Use a bigger --batch to need fewer requests, or set GEMINI_MODEL to another model "
            "(each model has its own daily limit).")