"""Tag every call with failure type, failure stage, root cause and severity using the model set in .env.

  python tag_calls.py --limit 5     try 5 calls first
  python tag_calls.py               tag every call that is not tagged yet (safe to stop and re-run)
  python tag_calls.py --retag       tag everything again (replaces old tags)
  python tag_calls.py --batch 10    send 10 calls per request (fewer requests, good when Google limits you)

The model sees ONLY the domain and the transcript. It never sees the planned outcome or scenario,
the same as a real reviewer who has just the call in front of them.
Calls it cannot tag get status 'failed' and are retried on the next run.
"""
import argparse
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone

from dotenv import load_dotenv

import config  # noqa: F401  (labels.py reads the allowed lists from it)
import labels
import llm

load_dotenv()

DB_PATH = os.getenv("DB_PATH", "failures.db")


class StopTagging(Exception):
    """Stop cleanly. Rows already saved stay saved."""


def ask(prompt, n_calls):
    """Ask the model. llm.py handles waiting for limits and clear stops for daily limits."""
    try:
        return llm.complete_json(prompt, task="tag", max_tokens=130 * n_calls + 300)
    except llm.StopRun as e:
        raise StopTagging(str(e))


def build_prompt(items):
    """items = [(call_id, domain, transcript), ...]"""
    calls = "\n\n".join(f"=== CALL {cid} | domain: {domain} ===\n{text}\n=== END CALL {cid} ==="
                         for cid, domain, text in items)
    return f"""You are a quality reviewer for a voice AI assistant that talks to customers of banks, airlines and retail companies.
Read each call transcript below and judge how the assistant ("Agent") did. Judge each call on its own, using only what is written in it.

Return ONLY a JSON object of the form {{"results": [ ... ]}} with exactly one entry per call. Each entry has these keys, in this order:
"call_id": the number from the call header
"reason": one short sentence on what went wrong, or that nothing did
"failure_type", "failure_stage", "root_cause", "severity": each must be exactly one of the allowed values below.

Allowed values and what they mean:
{labels.definitions_text()}

Rules:
- Choose the single most important problem. failure_stage is where that problem first showed up in the call.
- If the call went fine, use failure_type "no_failure", failure_stage "closing", root_cause "none", severity "low".
- Prefer a specific failure_type over "user_dropped". Use "user_dropped" only when nothing more specific explains it.

Calls to review ({len(items)}):

{calls}
"""


def parse_items(text):
    """Return a list of JSON objects from the model's answer."""
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    try:
        data = json.loads(t)
    except json.JSONDecodeError:
        found = re.search(r"\[.*\]", t, re.DOTALL) or re.search(r"\{.*\}", t, re.DOTALL)  # words around the JSON
        try:
            data = json.loads(found.group(0)) if found else None
        except json.JSONDecodeError:
            return []
    if isinstance(data, dict):
        data = data.get("calls") or data.get("results") or [data]
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def tag_batch(items):
    """Tag several calls in one request. Ask up to 2 times, the second time only for calls still missing.
    Returns {call_id: (labels or None, reason or None)}."""
    results = {cid: (None, "no answer") for cid, _, _ in items}
    pending = list(items)
    for _ in range(2):
        if not pending:
            break
        answers = parse_items(ask(build_prompt(pending), len(pending)))
        by_id = {}
        for a in answers:
            try:
                by_id[int(a.get("call_id"))] = a
            except (TypeError, ValueError):
                pass
        if not by_id and len(answers) == len(pending):    # the model forgot the ids
            by_id = {cid: a for (cid, _, _), a in zip(pending, answers)}
        still = []
        for item in pending:
            cid = item[0]
            if cid not in by_id:
                results[cid] = (None, "missing from the answer")
                still.append(item)
                continue
            out, why = labels.check_labels(by_id[cid])
            results[cid] = (out, why)
            if out is None:
                still.append(item)
        pending = still
    return results


def save(conn, call_id, out):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if out:
        conn.execute(
            "INSERT OR REPLACE INTO tags (call_id, failure_type, failure_stage, root_cause, severity, status, model_name, tagged_at) "
            "VALUES (?, ?, ?, ?, ?, 'ok', ?, ?)",
            (call_id, out["failure_type"], out["failure_stage"], out["root_cause"], out["severity"], llm.describe("tag"), now))
    else:
        conn.execute(
            "INSERT OR REPLACE INTO tags (call_id, failure_type, failure_stage, root_cause, severity, status, model_name, tagged_at) "
            "VALUES (?, NULL, NULL, NULL, NULL, 'failed', ?, ?)", (call_id, llm.describe("tag"), now))
    conn.commit()


def main():
    ap = argparse.ArgumentParser(description="Tag calls with the model set in .env.")
    ap.add_argument("--limit", type=int, default=0, help="tag only the next N calls")
    ap.add_argument("--pause", type=float, default=1.0, help="seconds between calls (default 1)")
    ap.add_argument("--retag", action="store_true", help="tag every call again")
    ap.add_argument("--batch", type=int, default=10, help="calls per request (default 10, use 1 for one at a time)")
    args = ap.parse_args()

    try:
        llm.check_provider()
    except llm.ProviderError as e:
        sys.exit(str(e))
    if not os.getenv(llm.key_name()):
        sys.exit(f"{llm.key_name()} is missing. Add it to .env and run again.")
    if not os.path.exists(DB_PATH):
        sys.exit(f"{DB_PATH} not found. Run: python setup_db.py --reset")

    with closing(sqlite3.connect(DB_PATH)) as conn:
        where = "" if args.retag else "WHERE t.call_id IS NULL OR t.status != 'ok'"
        try:
            todo = conn.execute(
                f"SELECT r.call_id, r.domain, r.transcript FROM raw_calls r "
                f"LEFT JOIN tags t ON t.call_id = r.call_id {where} ORDER BY r.call_id").fetchall()
        except sqlite3.OperationalError as e:
            sys.exit(f"Database problem: {e}. Run: python setup_db.py --reset")
        if conn.execute("SELECT COUNT(*) FROM tags WHERE model_name = 'demo'").fetchone()[0]:
            sys.exit("The database still has demo rows. Run: python setup_db.py --reset, then generate_data.py.")
        if args.limit:
            todo = todo[:args.limit]
        if not todo:
            print("Nothing to tag: every call already has a good tag.")
        else:
            print(f"Model: {llm.describe('tag')} | calls to tag: {len(todo)}")
        ok = failed = done = 0
        size = max(1, args.batch)
        try:
            for start in range(0, len(todo), size):
                chunk = todo[start:start + size]
                for call_id, (out, why) in tag_batch(chunk).items():
                    save(conn, call_id, out)
                    done += 1
                    if out:
                        ok += 1
                    else:
                        failed += 1
                        print(f"  call {call_id}: could not tag ({why})")
                print(f"  {done}/{len(todo)} done (ok {ok}, failed {failed})")
                if start + size < len(todo):
                    time.sleep(args.pause)
        except StopTagging as e:
            print(f"\nStopped: {e}")
            sys.exit(1)
        except llm.ProviderError as e:
            sys.exit(f"\n{e}")
        except KeyboardInterrupt:
            print("\nStopped by you. Saved tags are kept. Run again to continue.")
            sys.exit(1)

        print("\nTags now in the database:")
        print("  status:", dict(conn.execute("SELECT status, COUNT(*) FROM tags GROUP BY status")))
        print("  failure_type:", dict(conn.execute(
            "SELECT failure_type, COUNT(*) FROM tags WHERE status='ok' GROUP BY failure_type ORDER BY 2 DESC")))
        if failed:
            print(f"\n{failed} call(s) failed. Run the script again to retry them.")


if __name__ == "__main__":
    main()