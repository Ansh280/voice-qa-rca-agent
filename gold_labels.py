"""Hand-label 20 calls so we can measure how good the model's tags are.

  python gold_labels.py sample   writes gold_labeling.xlsx with 20 calls (picked WITHOUT looking at any tags)
  python gold_labels.py sample --force   start over: new blank file AND old labels cleared
  python gold_labels.py load     reads your filled-in gold_labeling.xlsx into the gold_labels table

How to label:
  1. Run sample. Open gold_labeling.xlsx.
  2. Do NOT look at the tags table or tag_calls.py output before you finish. Peeking ruins the test.
  3. For each call fill the four dropdown columns. The 'definitions' sheet says what each value means.
  4. Save the file, close it, run load.
"""
import os
import random
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone

import labels

DB_PATH = os.getenv("DB_PATH", "failures.db")
XLSX = "gold_labeling.xlsx"
N_CALLS = 20
MIN_CALLS = 60   # below this the 20 picks would be most of the dataset
SEED = 11


def pick_ids(conn, n):
    """Spread the picks across every domain x outcome cell, one per cell per round."""
    cells = defaultdict(list)
    for call_id, domain, outcome in conn.execute("SELECT call_id, domain, outcome FROM raw_calls"):
        cells[(domain, outcome)].append(call_id)
    rng = random.Random(SEED)
    keys = sorted(cells)
    rng.shuffle(keys)
    for ids in cells.values():
        rng.shuffle(ids)
    picked = []
    while len(picked) < n and any(cells.values()):
        for key in keys:
            if cells[key] and len(picked) < n:
                picked.append(cells[key].pop())
    return sorted(picked)


def cmd_sample(force):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.worksheet.datavalidation import DataValidation

    if os.path.exists(XLSX) and not force:
        sys.exit(f"{XLSX} already exists. Running sample again could erase your labels. "
                 "Use 'python gold_labels.py sample --force' only if you really want a fresh file.")
    with closing(sqlite3.connect(DB_PATH)) as conn:
        if conn.execute("SELECT COUNT(*) FROM gold_labels").fetchone()[0] and not force:
            sys.exit("gold_labels already has rows. Use --force to start over.")
        total = conn.execute("SELECT COUNT(*) FROM raw_calls").fetchone()[0]
        if total < MIN_CALLS and "--allow-small" not in sys.argv:
            sys.exit(f"Only {total} calls in raw_calls. Finish generate_data.py first: with fewer than {MIN_CALLS} calls "
                     f"the {N_CALLS} picks would be most of your data, not a fair sample.")
        if force:
            conn.execute("DELETE FROM gold_labels")   # old labels belong to the old file
            conn.commit()
        ids = pick_ids(conn, N_CALLS)
        rows = conn.execute(
            f"SELECT call_id, domain, transcript FROM raw_calls WHERE call_id IN ({','.join('?' * len(ids))}) "
            "ORDER BY call_id", ids).fetchall()

    wb = Workbook()
    ws = wb.active
    ws.title = "label"
    ws.append(["call_id", "domain", "transcript"] + labels.FIELDS)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    wrap = Alignment(wrap_text=True, vertical="top")
    for call_id, domain, transcript in rows:
        ws.append([call_id, domain, transcript, None, None, None, None])
        r = ws.max_row
        ws.row_dimensions[r].height = min(300, 16 * (transcript.count("\n") + 4))
        for col in "ABCDEFG":
            ws[f"{col}{r}"].alignment = wrap
    for col, width in zip("ABCDEFG", [9, 10, 95, 22, 22, 24, 11]):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"

    lists = wb.create_sheet("lists")
    for i, field in enumerate(labels.FIELDS, 1):
        lists.cell(row=1, column=i, value=field)
        for j, value in enumerate(labels.ALLOWED[field], 2):
            lists.cell(row=j, column=i, value=value)
    for i, field in enumerate(labels.FIELDS):
        letter = "ABCD"[i]
        dv = DataValidation(type="list", allow_blank=True,
                            formula1=f"=lists!${letter}$2:${letter}${1 + len(labels.ALLOWED[field])}",
                            showErrorMessage=True, errorTitle="Not allowed", error="Pick a value from the list.")
        ws.add_data_validation(dv)
        dv.add(f"{'DEFG'[i]}2:{'DEFG'[i]}{len(rows) + 1}")

    d = wb.create_sheet("definitions")
    d.append(["field", "value", "meaning"])
    for cell in d[1]:
        cell.font = Font(bold=True)
    for field in labels.FIELDS:
        for value in labels.ALLOWED[field]:
            d.append([field, value, labels.DEFINITIONS[field].get(value, "")])
    d.column_dimensions["A"].width, d.column_dimensions["B"].width, d.column_dimensions["C"].width = 16, 26, 90
    wb.save(XLSX)
    print(f"Wrote {XLSX} with {len(rows)} calls. Fill the four dropdown columns for every call.")
    print("Do NOT look at the model's tags until you have labeled all of them.")


def cmd_load():
    from openpyxl import load_workbook

    if not os.path.exists(XLSX):
        sys.exit(f"{XLSX} not found. Run: python gold_labels.py sample")
    ws = load_workbook(XLSX, data_only=True)["label"]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    good, problems, blank = [], [], 0
    with closing(sqlite3.connect(DB_PATH)) as conn:
        known = {r[0] for r in conn.execute("SELECT call_id FROM raw_calls")}
        for row in ws.iter_rows(min_row=2, values_only=True):
            call_id, _domain, _text, *values = row[:7]
            if call_id is None:
                continue
            if all(v in (None, "") for v in values):
                blank += 1
                continue
            if call_id not in known:
                problems.append(f"call {call_id}: not in raw_calls")
                continue
            out, why = labels.check_labels(dict(zip(labels.FIELDS, values)))
            if out is None:
                problems.append(f"call {call_id}: {why}")
                continue
            good.append((call_id, out["failure_type"], out["failure_stage"], out["root_cause"], out["severity"], now))
        conn.executemany(
            "INSERT OR REPLACE INTO gold_labels (call_id, failure_type, failure_stage, root_cause, severity, labeled_at) "
            "VALUES (?, ?, ?, ?, ?, ?)", good)
        conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM gold_labels").fetchone()[0]
    print(f"Loaded {len(good)} labeled calls. gold_labels now has {total} rows. Not labeled yet: {blank}.")
    for p in problems:
        print("  fix this row:", p)
    if blank or problems:
        print("Finish or fix those rows in the file, then run load again (it is safe to repeat).")
    elif total:
        print("All done. Next: python evaluate.py")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("sample", "load"):
        sys.exit(__doc__)
    if not os.path.exists(DB_PATH):
        sys.exit(f"{DB_PATH} not found. Run: python setup_db.py --reset")
    if sys.argv[1] == "sample":
        cmd_sample("--force" in sys.argv)
    else:
        cmd_load()