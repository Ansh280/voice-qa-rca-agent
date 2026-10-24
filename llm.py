"""The ONLY file that talks to the model provider. Pick the provider in .env:

  LLM_PROVIDER=groq        (default)  needs GROQ_API_KEY
  LLM_PROVIDER=gemini                 needs GOOGLE_API_KEY

Switching provider later means changing this one line, not the code.

Two kinds of problem are raised, so the other scripts stay simple:
  StopRun        a temporary or daily limit. Saved work is safe. Run again later.
  ProviderError  something to fix (bad key, wrong model name, request too big).
"""
import os
import re
import time

from dotenv import load_dotenv

import gemini_limits

load_dotenv()

PROVIDER = os.getenv("LLM_PROVIDER", "groq").strip().lower()

# Groq models. The free plan has a separate daily token budget PER MODEL, so we spread the work:
#   GROQ_GENERATE_MODEL writes the fake calls (big output), GROQ_MODEL tags calls and runs the agent.
# Groq retired llama-3.1-8b-instant and llama-3.3-70b-versatile on 2026-08-16 (their docs name
# openai/gpt-oss-20b as the replacement for the 8B). Run `python llm.py` to list the models YOUR key can use.
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_GENERATE_MODEL = os.getenv("GROQ_GENERATE_MODEL", "openai/gpt-oss-20b")
GROQ_AGENT_MODEL = os.getenv("GROQ_AGENT_MODEL", GROQ_MODEL)
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")

MAX_WAIT = 120                      # never sleep longer than this for a per-minute limit (seconds)
BUSY_WAITS = [5, 15, 30, 60, 90]    # waits when the service says "busy" (about 3.5 minutes in total)


class StopRun(Exception):
    """Limit reached or service busy. Saved work is safe."""


class ProviderError(Exception):
    """Needs a fix from you."""


def _is_reasoning(model):
    """gpt-oss models 'think' first, and the thinking uses up the token allowance."""
    return model.startswith("openai/gpt-oss")


def groq_extras(model):
    """Extra settings for reasoning models: keep the thinking short."""
    return {"reasoning_effort": "low"} if _is_reasoning(model) else {}


def token_allowance(model, base):
    """Room for the answer, plus room for the thinking on reasoning models."""
    return base + (1500 if _is_reasoning(model) else 0)


def key_name():
    return "GROQ_API_KEY" if PROVIDER == "groq" else "GOOGLE_API_KEY"


def describe(task="tag"):
    if PROVIDER == "groq":
        return f"groq / {GROQ_GENERATE_MODEL if task == 'generate' else GROQ_MODEL}"
    return f"gemini / {GEMINI_MODEL}"


def check_provider():
    if PROVIDER not in ("groq", "gemini"):
        raise ProviderError(f"LLM_PROVIDER must be groq or gemini, not '{PROVIDER}'. Fix it in .env.")


_clients = {}


def _client(name):
    if name not in _clients:
        key = os.getenv("GROQ_API_KEY" if name == "groq" else "GOOGLE_API_KEY")
        if not key:
            raise ProviderError(f"{'GROQ_API_KEY' if name == 'groq' else 'GOOGLE_API_KEY'} is missing. "
                                "Add the line to .env (no quotes), then run again.")
        if name == "groq":
            import groq
            _clients[name] = groq.Groq(api_key=key, max_retries=0)   # we do our own waiting
        else:
            from google import genai
            _clients[name] = genai.Client(api_key=key)
    return _clients[name]


def _seconds_to_wait(e):
    """How long Groq asks us to wait: the retry-after header first, then the text 'try again in 7m33s'."""
    try:
        header = e.response.headers.get("retry-after")
        if header:
            return float(header)
    except Exception:
        pass
    m = re.search(r"try again in (?:(\d+)h)?(?:(\d+)m(?!s))?(?:([\d.]+)s)?", str(e))
    if m and any(m.groups()):
        h, mi, s = (float(x) if x else 0.0 for x in m.groups())
        return h * 3600 + mi * 60 + s
    return None


def _human(seconds):
    return f"{seconds / 60:.0f} minutes" if seconds < 7200 else f"{seconds / 3600:.1f} hours"


def groq_chat(**kw):
    """Groq chat call with waiting for per-minute limits and clear stops for daily limits."""
    import groq
    client = _client("groq")
    for attempt in range(len(BUSY_WAITS) + 1):
        try:
            return client.chat.completions.create(**kw)
        except groq.RateLimitError as e:
            text = str(e)
            wait = _seconds_to_wait(e)
            if "per day" in text.lower():
                hours = f" Groq says to retry in about {_human(wait)}." if wait else ""
                raise StopRun("The free DAILY limit for this Groq model is used up." + hours +
                              " Saved work is safe. Run again after the reset, or use another model "
                              "(each model has its own daily budget): set GROQ_MODEL / GROQ_GENERATE_MODEL in .env. "
                              "A new key in the same organization will NOT help.")
            if attempt >= len(BUSY_WAITS):
                raise StopRun(f"Groq kept saying 'too many requests'. Its message: {text[:300]}")
            if wait is not None and wait > MAX_WAIT:
                raise StopRun(f"Groq asks you to wait {wait / 60:.0f} minutes. Saved work is safe. "
                              f"Run again later. Its message: {text[:300]}")
            time.sleep((wait if wait is not None else BUSY_WAITS[attempt]) + 1)
        except (groq.InternalServerError, groq.APIConnectionError) as e:
            if attempt >= len(BUSY_WAITS):
                raise StopRun(f"Groq stayed busy or unreachable ({type(e).__name__}). Saved work is safe. Run again later.")
            time.sleep(BUSY_WAITS[attempt])
        except groq.AuthenticationError:
            raise ProviderError("Groq rejected the key. Check GROQ_API_KEY in .env.")
        except groq.NotFoundError as e:
            raise ProviderError(f"Groq could not find that model (Groq retires models). Run  python llm.py  to list the "
                                f"models your key can use, then set GROQ_MODEL / GROQ_GENERATE_MODEL in .env. {e.message}")
        except groq.APIStatusError as e:
            if e.status_code == 413:
                raise ProviderError("The request is too big for Groq's free per-minute token limit. "
                                    f"Use a smaller --batch. {e.message}")
            raise ProviderError(f"Groq error {e.status_code}: {e.message} "
                                "(If this names a model, set GROQ_MODEL / GROQ_GENERATE_MODEL in .env to a current model.)")


def gemini_generate(**kw):
    """Gemini call with the same waiting rules."""
    from google.genai import errors as genai_errors
    client = _client("gemini")
    waits = [0] + BUSY_WAITS
    last = None
    for wait in waits:
        if wait:
            time.sleep(wait)
        try:
            return client.models.generate_content(**kw)
        except genai_errors.APIError as e:
            if gemini_limits.is_daily_quota(e):
                raise StopRun(gemini_limits.daily_quota_message(e))
            code = getattr(e, "code", None)
            if code in (429, 503):
                last = e
                continue
            if code in (401, 403):
                raise ProviderError("Google rejected the key. Check GOOGLE_API_KEY in .env.")
            if code == 404:
                raise ProviderError(f"Google could not find the model. Set GEMINI_MODEL in .env. {str(e)[:200]}")
            raise ProviderError(f"Gemini error {code}: {str(e)[:300]}")
    raise StopRun(f"Google stayed busy or over its limit. Its message: {str(last)[:300]} Saved work is safe. Run again later.")


def complete_json(prompt, task="tag", max_tokens=2000):
    """Send one prompt and return the model's text. The prompt must ask for a JSON object."""
    check_provider()
    if PROVIDER == "groq":
        model = GROQ_GENERATE_MODEL if task == "generate" else GROQ_MODEL
        kw = dict(model=model, messages=[{"role": "user", "content": prompt}],
                  temperature=1.0 if task == "generate" else 0,
                  max_completion_tokens=token_allowance(model, max_tokens), **groq_extras(model))
        if os.getenv("GROQ_JSON_MODE", "on").lower() != "off":   # set GROQ_JSON_MODE=off if Groq refuses json mode
            kw["response_format"] = {"type": "json_object"}
        resp = groq_chat(**kw)
        if resp.choices[0].finish_reason == "length":
            raise ProviderError("The model's answer was cut off (it ran out of tokens). Use a smaller --batch and run again.")
        return resp.choices[0].message.content or ""
    from google.genai import types
    resp = gemini_generate(
        model=GEMINI_MODEL, contents=prompt,
        config=types.GenerateContentConfig(temperature=1.0 if task == "generate" else 0,
                                           response_mime_type="application/json"),
    )
    return resp.text or ""


def list_models():
    """Model names the current key can use."""
    if PROVIDER == "groq":
        return sorted(m.id for m in _client("groq").models.list().data)
    return sorted(m.name for m in _client("gemini").models.list())


if __name__ == "__main__":
    # python llm.py  ->  list the model names your key can use right now
    try:
        check_provider()
        print(f"Provider: {PROVIDER}")
        names = list_models()
    except ProviderError as e:
        raise SystemExit(str(e))
    except Exception as e:   # bad key, no internet, and so on
        raise SystemExit(f"Could not list models: {type(e).__name__}: {str(e)[:300]}")
    print("Models your key can use (copy a name into .env):")
    for name in names:
        print("  ", name)