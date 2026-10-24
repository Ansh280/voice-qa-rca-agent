"""Create failures.db with the agreed schema.

Usage:
  python setup_db.py                 create the tables (safe to re-run, never deletes data)
  python setup_db.py --reset         delete failures.db first, then create it fresh
  python setup_db.py --demo          also insert 6 demo rows so you can test the server
  python setup_db.py --reset --demo  both
"""
import os
import sqlite3
import sys
from contextlib import closing

import config

DB_PATH = os.getenv("DB_PATH", "failures.db")


def in_list(values):
    """SQL fragment for a CHECK constraint, built from config so the lists live in one place."""
    return "(" + ", ".join("'" + v.replace("'", "''") + "'" for v in values) + ")"


TABLES = {
    "raw_calls": f"""
        CREATE TABLE IF NOT EXISTS raw_calls (
            call_id     INTEGER PRIMARY KEY,
            domain      TEXT NOT NULL CHECK (domain IN {in_list(config.ALLOWED_DOMAINS)}),
            outcome     TEXT NOT NULL CHECK (outcome IN {in_list(config.ALLOWED_OUTCOMES)}),
            call_date   TEXT NOT NULL CHECK (call_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
            transcript  TEXT NOT NULL
        )""",
    # One tag row per call. A failed tagging attempt has status 'failed' and empty label columns.
    "tags": f"""
        CREATE TABLE IF NOT EXISTS tags (
            call_id        INTEGER PRIMARY KEY REFERENCES raw_calls(call_id),
            failure_type   TEXT CHECK (failure_type  IN {in_list(config.ALLOWED_FAILURE_TYPES)}),
            failure_stage  TEXT CHECK (failure_stage IN {in_list(config.ALLOWED_FAILURE_STAGES)}),
            root_cause     TEXT CHECK (root_cause    IN {in_list(config.ALLOWED_ROOT_CAUSES)}),
            severity       TEXT CHECK (severity      IN {in_list(config.ALLOWED_SEVERITIES)}),
            status         TEXT NOT NULL CHECK (status IN {in_list(config.ALLOWED_TAG_STATUS)}),
            model_name     TEXT,
            tagged_at      TEXT
        )""",
    # Your hand labels. Fill these yourself, before looking at the tags table.
    "gold_labels": f"""
        CREATE TABLE IF NOT EXISTS gold_labels (
            call_id        INTEGER PRIMARY KEY REFERENCES raw_calls(call_id),
            failure_type   TEXT NOT NULL CHECK (failure_type  IN {in_list(config.ALLOWED_FAILURE_TYPES)}),
            failure_stage  TEXT NOT NULL CHECK (failure_stage IN {in_list(config.ALLOWED_FAILURE_STAGES)}),
            root_cause     TEXT NOT NULL CHECK (root_cause    IN {in_list(config.ALLOWED_ROOT_CAUSES)}),
            severity       TEXT NOT NULL CHECK (severity      IN {in_list(config.ALLOWED_SEVERITIES)}),
            labeled_at     TEXT
        )""",
    "qa_log": """
        CREATE TABLE IF NOT EXISTS qa_log (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            question  TEXT NOT NULL,
            answer    TEXT NOT NULL,
            asked_at  TEXT
        )""",
}

INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_raw_calls_date ON raw_calls(call_date)",
    "CREATE INDEX IF NOT EXISTS idx_raw_calls_domain ON raw_calls(domain)",
    "CREATE INDEX IF NOT EXISTS idx_tags_type ON tags(failure_type)",
]

# (call_id, domain, outcome, call_date, transcript)
DEMO_CALLS = [
    (1, "airline", "escalated", "2026-09-14", "Customer: I need to change my flight.\nAgent: Sure. Let me look that up.\nCustomer: Can I talk to a person?\nAgent: Let me look that up."),
    (2, "airline", "escalated", "2026-09-28", "Customer: My booking is wrong.\nAgent: I can help with that.\nCustomer: Please transfer me.\nAgent: I can help with that."),
    (3, "airline", "dropped", "2026-10-01", "Customer: I want a refund.\nAgent: Which flight?\nCustomer: Never mind.\n[call ended]"),
    (4, "banking", "resolved", "2026-10-01", "Customer: What is my balance?\nAgent: After verifying your identity, it is as shown in the app.\nCustomer: Thanks."),
    (5, "retail", "looped", "2026-09-30", "Customer: Where is my order?\nAgent: Please give the order number.\nCustomer: 4471.\nAgent: Please give the order number."),
    (6, "retail", "resolved", "2026-10-02", "Customer: I want to return a shirt.\nAgent: Done, a label is on its way.\nCustomer: Great."),
]
# (call_id, failure_type, failure_stage, root_cause, severity, status, model_name, tagged_at)
DEMO_TAGS = [
    (1, "failed_handoff", "handoff", "no_fallback_path", "high", "ok", "demo", "2026-10-03"),
    (2, "failed_handoff", "handoff", "no_fallback_path", "high", "ok", "demo", "2026-10-03"),
    (3, "user_dropped", "resolution", "missing_knowledge", "high", "ok", "demo", "2026-10-03"),
    (4, "no_failure", "closing", "none", "low", "ok", "demo", "2026-10-03"),
    (5, "repeat_loop", "understanding_request", "bad_intent_detection", "medium", "ok", "demo", "2026-10-03"),
    (6, "no_failure", "closing", "none", "low", "ok", "demo", "2026-10-03"),
]


def expected_columns(table):
    cols = list(config.SCHEMA[table])
    return (["id"] + cols) if table == "qa_log" else cols


def existing_columns(conn, table):
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def main():
    args = set(sys.argv[1:])
    unknown = args - {"--reset", "--demo"}
    if unknown:
        sys.exit(f"Unknown option(s): {sorted(unknown)}. Use --reset and/or --demo.")

    if "--reset" in args and os.path.exists(DB_PATH):
        os.remove(DB_PATH)
        print(f"Deleted old {DB_PATH}.")

    with closing(sqlite3.connect(DB_PATH)) as conn:
        # Stop if an old database with a different layout is still here.
        stale = []
        for table in list(config.SCHEMA) + ["calls"]:
            cols = existing_columns(conn, table)
            if not cols:
                continue
            if table == "calls" or cols != expected_columns(table):
                stale.append(table)
        if stale:
            sys.exit(f"{DB_PATH} has an old layout (tables: {stale}). Run: python setup_db.py --reset")

        for ddl in TABLES.values():
            conn.execute(ddl)
        for ddl in INDEXES:
            conn.execute(ddl)

        if "--demo" in args:
            conn.executemany("INSERT OR REPLACE INTO raw_calls VALUES (?, ?, ?, ?, ?)", DEMO_CALLS)
            conn.executemany("INSERT OR REPLACE INTO tags VALUES (?, ?, ?, ?, ?, ?, ?, ?)", DEMO_TAGS)
            print(f"Inserted {len(DEMO_CALLS)} demo calls. Remove them before real data: python setup_db.py --reset")
        conn.commit()

        # Final check: the real tables must match config.SCHEMA exactly.
        for table in config.SCHEMA:
            got, want = existing_columns(conn, table), expected_columns(table)
            if got != want:
                sys.exit(f"Table {table} does not match config.SCHEMA.\n  got:  {got}\n  want: {want}")
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in config.SCHEMA}

    print(f"{DB_PATH} is ready. Row counts: {counts}")


if __name__ == "__main__":
    main()