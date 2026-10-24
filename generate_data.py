"""Generate synthetic call transcripts into raw_calls.

How it works
  1. My code makes a fixed PLAN for every call: domain, outcome, date, and what happens in the call.
     The planted pattern lives here, so it does not depend on Gemini's mood.
  2. Gemini only writes the transcript text for each planned call (5 calls per request).
  3. Each transcript is checked, then saved. Nothing is written to the tags table.

Usage
  python generate_data.py --dry-run     show the plan, no Gemini calls, no database writes
  python generate_data.py --limit 10    generate only the next 10 missing calls (good first test)
  python generate_data.py               generate all missing calls (safe to stop and re-run)
  python generate_data.py --show 10     print 10 random saved transcripts so you can read them

Run python setup_db.py --reset first (without --demo) so no demo rows are in the database.
"""
import argparse
import json
import os
import random
import re
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta

from dotenv import load_dotenv

import config
import llm

load_dotenv()

DB_PATH = os.getenv("DB_PATH", "failures.db")

SEED = 7                       # same seed = same plan every run, so re-runs continue correctly
WEEKS = 8                      # calls are spread over the last 8 weeks


class StopGeneration(Exception):
    """Raised when we should stop cleanly. Saved rows stay saved."""


# ---------------------------------------------------------------- the plan
TOPICS = {
    "banking": ["check the account balance", "report a lost debit card", "dispute a card transaction",
                "update a mobile number", "ask about a loan EMI date", "reset the net banking password",
                "ask why a transfer is pending"],
    "airline": ["change a flight date", "get a refund for a cancelled flight", "add extra baggage",
                "fix a web check-in problem", "ask about a flight delay", "correct a name on a ticket",
                "choose a seat"],
    "retail": ["find out where an order is", "return an item", "check a refund status",
               "report a wrong item delivered", "change a delivery address", "apply a discount code",
               "ask about a warranty"],
}
STYLES = ["calm and polite", "in a hurry", "annoyed", "confused and unsure", "chatty, drifts off topic once",
          "gives very short answers", "anxious", "formal and precise"]

# What happens in the call, in plain words. These must never use the label names.
SCENARIOS = {
    "normal_resolved": "The agent understands the request, asks only for what it needs, and fully solves it. The customer thanks the agent.",
    "resolved_after_hiccup": "The customer has to repeat one detail once, but the agent recovers and fully solves the request.",
    "misheard_resolved": "Because of poor audio the agent mishears a name, number or date twice, then gets it right and solves the request.",
    "skipped_identity": "The agent shares account details or makes a change WITHOUT asking the customer to verify who they are (no OTP, no date of birth, no security question). Everything else sounds normal and the customer is happy.",
    "normal_escalated": "The agent tries to help, then clearly says it will transfer the customer to a human specialist and confirms the transfer smoothly.",
    "system_problem_escalated": "The agent says its system could not look something up, apologises, and transfers the customer to a human.",
    "human_ignored_escalated": "The customer asks to speak to a person at least 3 times. The agent ignores or deflects the first two requests (answers a different question or repeats a menu line) and only transfers after the third.",
    "human_ignored_dropped": "The customer asks to speak to a person at least 2 times. The agent ignores both and keeps repeating the same helpful-sounding line. The customer gives up and ends the call.",
    "loop_same_question": "The agent asks for the same piece of information again and again even though the customer already gave it. No progress is made and the call ends with nothing solved.",
    "loop_wrong_option": "The agent keeps misunderstanding the request and offers the wrong option over and over. The customer repeats themselves. The call ends stuck, with nothing solved.",
    "dropped_slow": "The agent gives long, unhelpful answers. The customer loses patience and ends the call before anything is solved.",
    "dropped_wrong_info": "The agent confidently gives wrong or made-up information (for example a wrong policy or amount). The customer notices, loses trust and ends the call.",
    "dropped_system_problem": "The agent says its system or lookup keeps failing and tries again several times. The customer hangs up.",
    "dropped_misheard": "The agent keeps mishearing the customer because of poor audio. The customer gives up and ends the call.",
}

# Outcome mix per domain. Exact counts are used (not dice rolls), so the data matches the plan.
# Airline shifts in weeks 6-8: more escalations.
DEFAULT_WEIGHTS = {"resolved": .42, "escalated": .22, "looped": .14, "dropped": .22}
WEIGHTS = {
    "banking": {"resolved": .42, "escalated": .25, "looped": .10, "dropped": .23},
    "retail": {"resolved": .40, "escalated": .18, "looped": .24, "dropped": .18},
    "airline_early": {"resolved": .43, "escalated": .24, "looped": .12, "dropped": .21},
    "airline_late": {"resolved": .23, "escalated": .44, "looped": .10, "dropped": .23},
}
# Share of airline escalated/dropped calls that are the "human request ignored" story.
IGNORED_EARLY, IGNORED_LATE = 0.10, 0.75   # weeks 1-5 vs weeks 6-8


def outcome_weights(domain, week):
    if domain == "airline":
        return WEIGHTS["airline_late" if week >= 6 else "airline_early"]
    return WEIGHTS.get(domain, DEFAULT_WEIGHTS)


def group_of(domain, week):
    """Calls are planned in groups. Airline has an early group and a late group."""
    return (domain, "late" if domain == "airline" and week >= 6 else "early")


def outcomes_for(n, weights):
    """Exact outcome counts for n calls (largest remainder rounding), in a fixed order."""
    raw = {k: weights[k] * n for k in weights}
    counts = {k: int(v) for k, v in raw.items()}
    leftover = n - sum(counts.values())
    for k in sorted(raw, key=lambda k: raw[k] - counts[k], reverse=True)[:leftover]:
        counts[k] += 1
    return [k for k in weights for _ in range(counts[k])]


def choose_ignored(candidates, share, rng):
    """Pick round(share * N) calls, spread across the weeks so no week is left empty."""
    k = round(len(candidates) * share)
    by_week = {}
    for c in candidates:
        by_week.setdefault(c["week"], []).append(c)
    for lst in by_week.values():
        rng.shuffle(lst)
    picked = []
    while len(picked) < k and any(by_week.values()):
        for wk in sorted(by_week):
            if by_week[wk] and len(picked) < k:
                picked.append(by_week[wk].pop())
    return {c["call_id"] for c in picked}


def pick_scenario(domain, outcome, rng):
    if outcome == "resolved":
        if domain == "banking" and rng.random() < 0.12:
            return "skipped_identity"
        return rng.choices(["normal_resolved", "resolved_after_hiccup", "misheard_resolved"], [.72, .20, .08])[0]
    if outcome == "escalated":
        return rng.choices(["normal_escalated", "system_problem_escalated"], [.80, .20])[0]
    if outcome == "looped":
        weights = [.65, .35] if domain == "retail" else [.5, .5]
        return rng.choices(["loop_same_question", "loop_wrong_option"], weights)[0]
    return rng.choices(["dropped_slow", "dropped_wrong_info", "dropped_system_problem", "dropped_misheard"],
                       [.35, .25, .25, .15])[0]


def build_plan(total, end_date):
    """One entry per call_id (1..total). Same seed, total and end_date give the same plan."""
    rng = random.Random(SEED)
    domains = list(config.ALLOWED_DOMAINS)
    per_domain = Counter(domains[i % len(domains)] for i in range(total))
    weeks_for = {}
    for d in domains:
        ws = [(k % WEEKS) + 1 for k in range(per_domain[d])]
        rng.shuffle(ws)
        weeks_for[d] = ws

    used = Counter()
    calls = []
    for i in range(total):
        domain = domains[i % len(domains)]
        week = weeks_for[domain][used[domain]]
        used[domain] += 1
        week_end = end_date - timedelta(days=(WEEKS - week) * 7)
        calls.append({
            "call_id": i + 1, "domain": domain, "week": week,
            "call_date": (week_end - timedelta(days=rng.randint(0, 6))).isoformat(),
            "topic": rng.choice(TOPICS.get(domain, ["a general question"])),
            "style": rng.choice(STYLES), "lines": rng.randint(6, 12),
        })

    groups = {}
    for c in calls:
        groups.setdefault(group_of(c["domain"], c["week"]), []).append(c)
    for (domain, part), members in groups.items():
        outs = outcomes_for(len(members), outcome_weights(domain, members[0]["week"]))
        rng.shuffle(outs)
        for c, outcome in zip(members, outs):
            c["outcome"] = outcome
        ignored = set()
        if domain == "airline":
            cands = [c for c in members if c["outcome"] in ("escalated", "dropped")]
            ignored = choose_ignored(cands, IGNORED_LATE if part == "late" else IGNORED_EARLY, rng)
        for c in members:
            if c["call_id"] in ignored:
                c["scenario"] = "human_ignored_" + c["outcome"]
            else:
                c["scenario"] = pick_scenario(domain, c["outcome"], rng)
    return {c["call_id"]: c for c in calls}


def print_plan_summary(plan):
    rows = list(plan.values())
    print(f"\nPlan: {len(rows)} calls")
    print("\nCalls per domain and outcome:")
    outcomes = list(config.ALLOWED_OUTCOMES)
    print(f"  {'domain':<10}" + "".join(f"{o:>11}" for o in outcomes) + f"{'total':>9}")
    for d in config.ALLOWED_DOMAINS:
        sub = [r for r in rows if r["domain"] == d]
        c = Counter(r["outcome"] for r in sub)
        print(f"  {d:<10}" + "".join(f"{c[o]:>11}" for o in outcomes) + f"{len(sub):>9}")
    total = Counter(r["outcome"] for r in rows)
    print("  overall % " + "".join(f"{100 * total[o] / len(rows):>10.0f}%" for o in outcomes))
    print("\nPlanted pattern, airline 'human request ignored' calls per week (week 8 = newest):")
    air = [r for r in rows if r["domain"] == "airline"]
    for wk in range(1, WEEKS + 1):
        sub = [r for r in air if r["week"] == wk]
        n = sum(r["scenario"].startswith("human_ignored") for r in sub)
        print(f"  week {wk}: {n} of {len(sub)} airline calls  {'#' * n}")


# ---------------------------------------------------------------- the model
# Groq's free 8B model allows 6,000 tokens per minute, so Groq gets smaller batches.
DEFAULT_BATCH = 5 if llm.PROVIDER == "groq" else 10


def call_model(prompt, n_calls):
    """Ask the model for n_calls transcripts. llm.py handles waiting and limits."""
    try:
        return llm.complete_json(prompt, task="generate", max_tokens=450 * n_calls + 300)
    except llm.StopRun as e:
        raise StopGeneration(str(e))


def build_prompt(items):
    specs = "\n".join(
        f"{n}. slot={it['call_id']} | domain={it['domain']} | topic: {it['topic']} | customer: {it['style']} | "
        f"what happens: {SCENARIOS[it['scenario']]} | about {it['lines']} lines"
        for n, it in enumerate(items, 1))
    return f"""You write realistic, fictional phone call transcripts between a customer and a voice AI assistant called "Agent".
Write exactly {len(items)} transcripts, one for each spec below.

Rules:
- Each transcript is plain text of 6 to 12 lines. Every line starts with "Customer:" or "Agent:". Nothing else.
- Sound like real speech: short sentences, small fillers, natural slips. Do not make the calls sound alike.
  Vary the openings (sometimes the agent greets first, sometimes the customer is already mid-sentence), names, numbers and wording.
- Follow "what happens" exactly. Never describe it. No narration, no brackets, no stage directions.
- Never use words like "scenario", "failure", "root cause" or any label. Do not end with a lesson or summary.
- People, flight numbers, order numbers and amounts are all fictional.

Return ONLY a JSON object of this shape, with no markdown: {{"calls": [{{"slot": <the slot number>, "transcript": "<lines separated by \\n>"}}, ...]}}

Specs:
{specs}
"""


def parse_items(text):
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    try:
        data = json.loads(t)
    except json.JSONDecodeError:
        found = re.search(r"\[.*\]", t, re.DOTALL)   # the model added words around the JSON
        try:
            data = json.loads(found.group(0)) if found else None
        except json.JSONDecodeError:
            return []
    if isinstance(data, dict):
        data = data.get("calls") or data.get("transcripts") or [data]
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


# ---------------------------------------------------------------- checks
LABEL_WORDS = ["root cause", "failure type", "scenario", "severity"]
for _name in dir(config):
    if _name.startswith("ALLOWED_"):
        LABEL_WORDS += [v for v in getattr(config, _name) if "_" in v]   # e.g. failed_handoff
LINE_RE = re.compile(r"^(Customer|Agent):\s*\S")


def clean_transcript(raw):
    """Return (text, None) if the transcript is usable, else (None, reason)."""
    if not isinstance(raw, str):
        return None, "transcript is not text"
    lines = [ln.strip() for ln in raw.replace("\r", "").split("\n") if ln.strip()]
    if not 5 <= len(lines) <= 14:
        return None, f"{len(lines)} lines"
    if not all(LINE_RE.match(ln) for ln in lines):
        return None, "a line does not start with Customer: or Agent:"
    if {ln.split(":")[0] for ln in lines} != {"Customer", "Agent"}:
        return None, "only one speaker"
    text = "\n".join(lines)
    if not 150 <= len(text) <= 3500:
        return None, f"{len(text)} characters"
    low = text.lower()
    for word in LABEL_WORDS:
        if word in low:
            return None, f"contains label word '{word}'"
    return text, None


# ---------------------------------------------------------------- running
def generate(conn, plan, todo, batch_size, pause):
    seen = {r[0] for r in conn.execute("SELECT transcript FROM raw_calls")}
    saved, skipped = 0, []
    for start in range(0, len(todo), batch_size):
        pending = list(todo[start:start + batch_size])
        batch_ids = list(pending)
        for attempt in range(1, 4):          # first try + up to 2 retries for failed slots only
            if not pending:
                break
            items = parse_items(call_model(build_prompt([plan[i] for i in pending]), len(pending)))
            by_slot = {}
            for it in items:
                try:
                    by_slot[int(it.get("slot"))] = it
                except (TypeError, ValueError):
                    pass
            if not by_slot and len(items) == len(pending):   # model forgot the slot numbers
                by_slot = dict(zip(pending, items))
            rows = []
            for cid in list(pending):
                it = by_slot.get(cid)
                if it is None:
                    print(f"  call {cid}: missing from the answer (try {attempt})")
                    continue
                text, why = clean_transcript(it.get("transcript"))
                if why is None and text in seen:
                    why = "identical to a saved transcript"
                if why:
                    print(f"  call {cid}: rejected, {why} (try {attempt})")
                    continue
                p = plan[cid]
                rows.append((cid, p["domain"], p["outcome"], p["call_date"], text))
                seen.add(text)
                pending.remove(cid)
            if rows:
                conn.executemany(
                    "INSERT OR IGNORE INTO raw_calls (call_id, domain, outcome, call_date, transcript) "
                    "VALUES (?, ?, ?, ?, ?)", rows)
                conn.commit()
                saved += len(rows)
        skipped += pending
        print(f"Batch {batch_ids[0]}-{batch_ids[-1]}: saved {len(batch_ids) - len(pending)} of {len(batch_ids)}"
              f"   (total saved this run: {saved})")
        if start + batch_size < len(todo):
            time.sleep(pause)
    return saved, skipped


def show_saved_summary(conn):
    print("\nSaved in the database:")
    print("  per domain:", dict(conn.execute("SELECT domain, COUNT(*) FROM raw_calls GROUP BY domain")))
    print("  per outcome:", dict(conn.execute("SELECT outcome, COUNT(*) FROM raw_calls GROUP BY outcome")))
    print("  per week:")
    for week, n in conn.execute("SELECT strftime('%Y-W%W', call_date), COUNT(*) FROM raw_calls GROUP BY 1 ORDER BY 1"):
        print(f"    {week}: {n}")


def show_random(conn, n):
    rows = conn.execute("SELECT call_id, domain, outcome, call_date, transcript FROM raw_calls "
                        "ORDER BY RANDOM() LIMIT ?", (n,)).fetchall()
    for cid, domain, outcome, call_date, text in rows:
        print(f"\n===== call {cid} | {domain} | {outcome} | {call_date} =====\n{text}")


def main():
    ap = argparse.ArgumentParser(description="Generate synthetic call transcripts into raw_calls.")
    ap.add_argument("--calls", type=int, default=135, help="total calls in the plan (default 135)")
    ap.add_argument("--limit", type=int, default=0, help="generate only the next N missing calls")
    ap.add_argument("--batch", type=int, default=DEFAULT_BATCH, help=f"calls per request (default {DEFAULT_BATCH})")
    ap.add_argument("--pause", type=float, default=4.0, help="seconds between requests (default 4)")
    ap.add_argument("--end-date", default=None, help="newest call date, YYYY-MM-DD (default today)")
    ap.add_argument("--dry-run", action="store_true", help="show the plan only")
    ap.add_argument("--show", type=int, default=0, help="print N random saved transcripts and exit")
    args = ap.parse_args()

    if set(config.ALLOWED_OUTCOMES) != set(DEFAULT_WEIGHTS):
        sys.exit(f"config.ALLOWED_OUTCOMES is {config.ALLOWED_OUTCOMES} but this script plans for "
                 f"{list(DEFAULT_WEIGHTS)}. Make them match.")
    try:
        end_date = date.fromisoformat(args.end_date) if args.end_date else date.today()
    except ValueError:
        sys.exit("--end-date must look like 2026-10-04")

    if args.show:
        with closing(sqlite3.connect(DB_PATH)) as conn:
            show_random(conn, args.show)
        return

    plan = build_plan(args.calls, end_date)
    if args.dry_run:
        print(f"End date: {end_date}")
        print_plan_summary(plan)
        return

    try:
        llm.check_provider()
    except llm.ProviderError as e:
        sys.exit(str(e))
    if not os.getenv(llm.key_name()):
        sys.exit(f"{llm.key_name()} is missing. Add it to .env and run again.")
    if not os.path.exists(DB_PATH):
        sys.exit(f"{DB_PATH} not found. Run: python setup_db.py --reset")

    with closing(sqlite3.connect(DB_PATH)) as conn:
        try:
            existing = {r[0] for r in conn.execute("SELECT call_id FROM raw_calls")}
            if conn.execute("SELECT COUNT(*) FROM tags WHERE model_name = 'demo'").fetchone()[0]:
                sys.exit("The database still has demo rows. Run: python setup_db.py --reset")
        except sqlite3.OperationalError as e:
            sys.exit(f"Database problem: {e}. Run: python setup_db.py --reset")

        todo = [cid for cid in plan if cid not in existing]
        if args.limit:
            todo = todo[:args.limit]
        if not todo:
            print("Nothing to do: all planned calls are already saved.")
            show_saved_summary(conn)
            return

        print(f"Model: {llm.describe('generate')} | end date: {end_date} | already saved: {len(existing)} | "
              f"generating now: {len(todo)}")
        if len(existing) and not args.end_date:
            print("Note: if you stopped on a different day, pass the same --end-date so the weeks line up.")
        try:
            batch = max(1, args.batch)
            if llm.PROVIDER == "groq" and "8b" in llm.GROQ_GENERATE_MODEL.lower() and batch > 6:
                print("Note: Groq's free 8B model allows 6,000 tokens per minute, so batch is limited to 6.")
                batch = 6
            saved, skipped = generate(conn, plan, todo, batch, args.pause)
        except StopGeneration as e:
            print(f"\nStopped: {e}")
            sys.exit(1)
        except llm.ProviderError as e:
            sys.exit(f"\n{e}")
        except KeyboardInterrupt:
            print("\nStopped by you. Everything saved so far is kept. Run again to continue.")
            sys.exit(1)

        print(f"\nDone. Saved {saved} new calls.")
        if skipped:
            print(f"Could not produce valid transcripts for calls {skipped}. Run the script again to retry them.")
        show_saved_summary(conn)
        print("\nNext: read 10 of them yourself:  python generate_data.py --show 10")


if __name__ == "__main__":
    main()