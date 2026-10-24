import json
import os
import sqlite3
from contextlib import asynccontextmanager, closing
from typing import Dict, List

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

import config  # allowed lists live here
import llm     # the only file that talks to Groq or Gemini (choose in .env: LLM_PROVIDER)

load_dotenv()

DB_PATH = os.getenv("DB_PATH", "failures.db")
MAX_ROUNDS = 6  # most tool-calling rounds the agent may use for one question

# Read the allowed lists from config.py. If config.py uses other names, fall back to the agreed lists
# and print a warning at startup (see run_checks), so the server never crashes on this.
DEFAULT_DOMAINS = ["banking", "airline", "retail"]
DEFAULT_FAILURE_TYPES = [
    "misunderstood_intent", "wrong_answer", "repeat_loop", "failed_handoff",
    "skipped_required_step", "system_error", "user_dropped", "no_failure",
]
ALLOWED_DOMAINS = list(getattr(config, "ALLOWED_DOMAINS", DEFAULT_DOMAINS))
ALLOWED_FAILURE_TYPES = list(getattr(config, "ALLOWED_FAILURE_TYPES", DEFAULT_FAILURE_TYPES))

REQUIRED_COLUMNS = {
    "raw_calls": {"call_id", "domain", "call_date", "transcript"},
    "tags": {"call_id", "failure_type", "failure_stage", "status"},
    "qa_log": {"question", "answer", "asked_at"},
}


def run_checks() -> List[str]:
    """Return a list of setup problems that would make /explain fail. Empty list = ready."""
    problems = []
    for name in ("ALLOWED_DOMAINS", "ALLOWED_FAILURE_TYPES"):
        if not hasattr(config, name):
            problems.append(f"config.py has no {name}. Using the default list instead. Add {name} to config.py.")
    if llm.PROVIDER not in ("groq", "gemini"):
        problems.append(f"LLM_PROVIDER is '{llm.PROVIDER}'. It must be groq or gemini. Fix it in .env.")
    elif not os.getenv(llm.key_name()):
        problems.append(f"{llm.key_name()} is missing. Add the line {llm.key_name()}=your_key to .env (no quotes), then restart.")
    if not os.path.exists(DB_PATH):
        problems.append(f"{DB_PATH} was not found in this folder. Run setup_db.py first.")
        return problems
    with closing(sqlite3.connect(DB_PATH)) as conn:
        for table, needed in REQUIRED_COLUMNS.items():
            cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if not cols:
                problems.append(f"Table '{table}' does not exist. Fix setup_db.py and run it again.")
            elif needed - cols:
                problems.append(f"Table '{table}' is missing columns: {sorted(needed - cols)}. Fix setup_db.py and rebuild the database.")
    return problems


def _query(sql: str, params: tuple = ()) -> List[Dict]:
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


# Time windows count back from the newest call in the data, not from today.
LATEST = "(SELECT MAX(call_date) FROM raw_calls)"


def _bad_domain(domain: str):
    if domain != "all" and domain not in ALLOWED_DOMAINS:
        return {"error": f"Unknown domain '{domain}'. Allowed: {ALLOWED_DOMAINS} or 'all'."}
    return None


def _bad_failure_type(failure_type: str):
    if failure_type not in ALLOWED_FAILURE_TYPES:
        return {"error": f"Unknown failure_type '{failure_type}'. Allowed: {ALLOWED_FAILURE_TYPES}."}
    return None


# --- TOOLS (read-only SQL). The docstrings are what Gemini reads; Groq reads TOOL_SCHEMAS below. ---
def get_failure_summary(domain: str, weeks: int = 4):
    """Count failures by failure_type for one domain over the last N weeks of data.
    domain must be one of the allowed domains or 'all'. Excludes calls tagged no_failure.
    Returns a list of {failure_type, count}, biggest first. An empty list means no data."""
    err = _bad_domain(domain)
    if err:
        return err
    weeks = max(1, min(int(weeks), 52))
    domain_filter = "" if domain == "all" else "AND r.domain = ?"
    params = [f"-{weeks * 7} days"] + ([] if domain == "all" else [domain])
    return _query(
        f"""SELECT t.failure_type, COUNT(*) AS count
            FROM tags t JOIN raw_calls r ON r.call_id = t.call_id
            WHERE t.status = 'ok' AND t.failure_type != 'no_failure'
              AND r.call_date >= date({LATEST}, ?) {domain_filter}
            GROUP BY t.failure_type ORDER BY count DESC""",
        tuple(params),
    )


def get_trend(failure_type: str, domain: str = "all"):
    """Weekly count of one failure_type, oldest to newest, for the last 8 weeks that have data.
    domain is an allowed domain or 'all'. Weeks with zero cases do not appear in the list.
    Returns a list of {week, count}. An empty list means no data."""
    err = _bad_failure_type(failure_type) or _bad_domain(domain)
    if err:
        return err
    domain_filter = "" if domain == "all" else "AND r.domain = ?"
    params = [failure_type] + ([] if domain == "all" else [domain])
    rows = _query(
        f"""SELECT strftime('%Y-W%W', r.call_date) AS week, COUNT(*) AS count
            FROM tags t JOIN raw_calls r ON r.call_id = t.call_id
            WHERE t.status = 'ok' AND t.failure_type = ? {domain_filter}
            GROUP BY week ORDER BY week""",
        tuple(params),
    )
    return rows[-8:]


def get_dropoff_stages(domain: str):
    """Count failures by failure_stage (where in the call it went wrong) for one domain or 'all'.
    Excludes calls tagged no_failure. Returns a list of {failure_stage, count}, biggest first."""
    err = _bad_domain(domain)
    if err:
        return err
    domain_filter = "" if domain == "all" else "AND r.domain = ?"
    params = () if domain == "all" else (domain,)
    return _query(
        f"""SELECT t.failure_stage, COUNT(*) AS count
            FROM tags t JOIN raw_calls r ON r.call_id = t.call_id
            WHERE t.status = 'ok' AND t.failure_type != 'no_failure' {domain_filter}
            GROUP BY t.failure_stage ORDER BY count DESC""",
        params,
    )


def get_example_calls(failure_type: str, domain: str = "all", limit: int = 3):
    """Short transcript excerpts (first 500 characters) as evidence for one failure_type.
    domain is an allowed domain or 'all'. limit is 1 to 5. Returns a list of {call_id, domain, excerpt}."""
    err = _bad_failure_type(failure_type) or _bad_domain(domain)
    if err:
        return err
    limit = max(1, min(int(limit), 5))
    domain_filter = "" if domain == "all" else "AND r.domain = ?"
    params = [failure_type] + ([] if domain == "all" else [domain]) + [limit]
    return _query(
        f"""SELECT r.call_id, r.domain, substr(r.transcript, 1, 500) AS excerpt
            FROM tags t JOIN raw_calls r ON r.call_id = t.call_id
            WHERE t.status = 'ok' AND t.failure_type = ? {domain_filter}
            ORDER BY r.call_date DESC LIMIT ?""",
        tuple(params),
    )


_DOMAIN_ENUM = ALLOWED_DOMAINS + ["all"]
TOOL_SCHEMAS = [
    {"name": "get_failure_summary",
     "description": "Count failures by failure_type for one domain over the last N weeks of data. Excludes calls tagged "
                    "no_failure. Returns a list of {failure_type, count}, biggest first. An empty list means no data.",
     "input_schema": {"type": "object", "properties": {
         "domain": {"type": "string", "enum": _DOMAIN_ENUM},
         "weeks": {"type": "integer", "minimum": 1, "maximum": 52, "description": "How many weeks back. Default 4."},
     }, "required": ["domain"]}},
    {"name": "get_trend",
     "description": "Weekly count of one failure_type, oldest to newest, for the last 8 weeks that have data. Weeks with "
                    "zero cases do not appear. Returns a list of {week, count}. An empty list means no data.",
     "input_schema": {"type": "object", "properties": {
         "failure_type": {"type": "string", "enum": ALLOWED_FAILURE_TYPES},
         "domain": {"type": "string", "enum": _DOMAIN_ENUM, "description": "Default 'all'."},
     }, "required": ["failure_type"]}},
    {"name": "get_dropoff_stages",
     "description": "Count failures by failure_stage (where in the call it went wrong) for one domain or 'all'. Excludes "
                    "calls tagged no_failure. Returns a list of {failure_stage, count}, biggest first.",
     "input_schema": {"type": "object", "properties": {
         "domain": {"type": "string", "enum": _DOMAIN_ENUM},
     }, "required": ["domain"]}},
    {"name": "get_example_calls",
     "description": "Short transcript excerpts (first 500 characters) as evidence for one failure_type. "
                    "Returns a list of {call_id, domain, excerpt}.",
     "input_schema": {"type": "object", "properties": {
         "failure_type": {"type": "string", "enum": ALLOWED_FAILURE_TYPES},
         "domain": {"type": "string", "enum": _DOMAIN_ENUM, "description": "Default 'all'."},
         "limit": {"type": "integer", "minimum": 1, "maximum": 5, "description": "Default 3."},
     }, "required": ["failure_type"]}},
]
TOOL_FUNCS = {f.__name__: f for f in (get_failure_summary, get_trend, get_dropoff_stages, get_example_calls)}


def run_tool(name: str, args: dict):
    fn = TOOL_FUNCS.get(name)
    if fn is None:
        return {"error": f"Unknown tool '{name}'."}
    try:
        return fn(**(args or {}))
    except (TypeError, ValueError, sqlite3.Error) as e:
        return {"error": f"{type(e).__name__}: {e}"}


def _log_qa(question: str, answer: str):
    """Save the Q&A in its own table. A logging failure must never break the answer."""
    try:
        with closing(sqlite3.connect(DB_PATH)) as conn:
            conn.execute(
                "INSERT INTO qa_log (question, answer, asked_at) VALUES (?, ?, datetime('now'))",
                (question, answer),
            )
            conn.commit()
    except sqlite3.Error:
        pass


def system_prompt() -> str:
    return (
        "You are a root cause analysis agent for voice AI call failures. "
        f"Allowed domains: {ALLOWED_DOMAINS}. "
        f"Allowed failure types: {ALLOWED_FAILURE_TYPES}. "
        "Time windows count back from the newest call in the data, not from today. "
        "RULES: "
        "1. Call the tools first. Use ONLY numbers returned by the tools. Never guess or estimate. "
        "2. If the tools return an empty list or an error, say 'not enough data' for that part. "
        "3. Give the evidence, then the likely root cause, then one recommended fix. "
        "4. If the question is not about call failures, say you can only answer questions about the call data."
    )


def run_agent_groq(question: str) -> str:
    """Groq: the model asks for tools, we run the SQL, we send the numbers back, until it writes the answer."""
    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                "parameters": t["input_schema"]}} for t in TOOL_SCHEMAS]
    messages = [{"role": "system", "content": system_prompt()}, {"role": "user", "content": question}]
    for _ in range(MAX_ROUNDS):
        resp = llm.groq_chat(model=llm.GROQ_AGENT_MODEL, messages=messages, tools=tools, tool_choice="auto",
                             temperature=0, max_completion_tokens=llm.token_allowance(llm.GROQ_AGENT_MODEL, 1500),
                             **llm.groq_extras(llm.GROQ_AGENT_MODEL))
        msg = resp.choices[0].message
        if not msg.tool_calls:
            return (msg.content or "").strip()
        messages.append({"role": "assistant", "content": msg.content or "", "tool_calls": [
            {"id": tc.id, "type": "function",
             "function": {"name": tc.function.name, "arguments": tc.function.arguments}} for tc in msg.tool_calls]})
        for tc in msg.tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            messages.append({"role": "tool", "tool_call_id": tc.id,
                             "content": json.dumps(run_tool(tc.function.name, args))})
    return "I could not finish the analysis in the allowed number of steps. Try a more specific question."


def run_agent_gemini(question: str) -> str:
    """Gemini runs the tool loop by itself (automatic function calling)."""
    from google.genai import types
    resp = llm.gemini_generate(
        model=llm.GEMINI_MODEL, contents=question,
        config=types.GenerateContentConfig(
            system_instruction=system_prompt(),
            tools=[get_failure_summary, get_trend, get_dropoff_stages, get_example_calls],
            temperature=0.2),
    )
    return (resp.text or "").strip()


def run_agent(question: str) -> str:
    llm.check_provider()
    return run_agent_groq(question) if llm.PROVIDER == "groq" else run_agent_gemini(question)


# --- API ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    for problem in run_checks():
        print(f"[SETUP PROBLEM] {problem}")
    yield


app = FastAPI(title="Voice QA Root Cause Agent", lifespan=lifespan)


class ExplainRequest(BaseModel):
    question: str


@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse(url="/docs")


@app.get("/health")
def health():
    """Open http://127.0.0.1:8000/health to see what is wrong, if anything."""
    problems = run_checks()
    counts = {}
    if os.path.exists(DB_PATH):
        for table in ("raw_calls", "tags", "gold_labels", "qa_log"):
            try:
                counts[table] = _query(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]
            except sqlite3.Error:
                counts[table] = "table missing"
    agent_model = llm.GROQ_AGENT_MODEL if llm.PROVIDER == "groq" else llm.GEMINI_MODEL
    return {"ready": not problems, "problems": problems, "row_counts": counts,
            "provider": llm.PROVIDER, "model": agent_model}


@app.post("/explain")
def explain(request: ExplainRequest):  # plain def: FastAPI runs it in a worker thread
    question = request.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question is empty.")

    # Only stop for problems that would make the call fail anyway (missing key, database, tables).
    blocking = [p for p in run_checks() if not p.startswith("config.py has no")]
    if blocking:
        raise HTTPException(status_code=503, detail=blocking)

    try:
        answer = run_agent(question)
    except llm.StopRun as e:
        raise HTTPException(status_code=503, detail=str(e))
    except llm.ProviderError as e:
        raise HTTPException(status_code=502, detail=str(e))

    answer = answer or "No answer was returned. Try rephrasing the question."
    _log_qa(question, answer)
    return {"explanation": answer}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)