"""Compare the model's tags with your hand labels and print the agreement rates.

  python evaluate.py

Also writes evaluation_report.md so you can paste the numbers into your README.
"""
import math
import os
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import date

import labels

DB_PATH = os.getenv("DB_PATH", "failures.db")
REPORT = "evaluation_report.md"


def wilson(k, n, z=1.96):
    """Approximate 95% range for a rate from a small sample."""
    if n == 0:
        return 0.0, 0.0
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def fmt(k, n):
    lo, hi = wilson(k, n)
    return f"{k}/{n} = {100 * k / n:.0f}%  (95% range {100 * lo:.0f}-{100 * hi:.0f}%)"


def main():
    if not os.path.exists(DB_PATH):
        sys.exit(f"{DB_PATH} not found.")
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        gold = conn.execute(
            "SELECT g.call_id, r.domain, substr(replace(r.transcript, char(10), ' '), 1, 170) AS excerpt, "
            "g.failure_type AS g_failure_type, g.failure_stage AS g_failure_stage, "
            "g.root_cause AS g_root_cause, g.severity AS g_severity, "
            "t.failure_type AS m_failure_type, t.failure_stage AS m_failure_stage, "
            "t.root_cause AS m_root_cause, t.severity AS m_severity, t.model_name AS model "
            "FROM gold_labels g JOIN raw_calls r ON r.call_id = g.call_id "
            "LEFT JOIN tags t ON t.call_id = g.call_id AND t.status = 'ok' ORDER BY g.call_id").fetchall()
    if not gold:
        sys.exit("gold_labels is empty. Run: python gold_labels.py sample, label the calls, then python gold_labels.py load")
    missing = [r["call_id"] for r in gold if r["m_failure_type"] is None]
    rows = [r for r in gold if r["m_failure_type"] is not None]
    if not rows:
        sys.exit("None of your labeled calls has a good tag yet. Run: python tag_calls.py")
    n = len(rows)
    models = sorted({r["model"] for r in rows})

    lines = [f"# Tagging accuracy check ({date.today()})", "",
             f"Compared the model's tags ({', '.join(models)}) with my own hand labels on {n} calls.", ""]
    lines += ["| What was compared | Agreement |", "| --- | --- |"]
    for field in labels.FIELDS:
        k = sum(r[f"g_{field}"] == r[f"m_{field}"] for r in rows)
        lines.append(f"| {field} (exact match) | {fmt(k, n)} |")
    all4 = sum(all(r[f"g_{f}"] == r[f"m_{f}"] for f in labels.FIELDS) for r in rows)
    lines.append(f"| all four fields match | {fmt(all4, n)} |")
    detect = sum((r["g_failure_type"] == "no_failure") == (r["m_failure_type"] == "no_failure") for r in rows)
    lines.append(f"| agree on failure vs no failure | {fmt(detect, n)} |")
    order = labels.ALLOWED["severity"]
    near = sum(abs(order.index(r["g_severity"]) - order.index(r["m_severity"])) <= 1 for r in rows)
    lines.append(f"| severity within one level | {fmt(near, n)} |")

    pairs = Counter((r["g_failure_type"], r["m_failure_type"]) for r in rows if r["g_failure_type"] != r["m_failure_type"])
    if pairs:
        lines += ["", "## Most common failure_type disagreements", "", "| My label | Model's label | Calls |", "| --- | --- | --- |"]
        lines += [f"| {g} | {m} | {c} |" for (g, m), c in pairs.most_common(6)]

    diffs = [(r, f) for r in rows for f in labels.FIELDS if r[f"g_{f}"] != r[f"m_{f}"]]
    if diffs:
        lines += ["", "## Every disagreement (read these: the model or my label may be wrong)", ""]
        for r, f in diffs:
            lines.append(f"- call {r['call_id']} ({r['domain']}), {f}: me `{r['g_' + f]}`, model `{r['m_' + f]}`. \"{r['excerpt']}\"")
    if missing:
        lines += ["", f"Not compared (no good tag yet): calls {missing}"]
    lines += ["", "## Limits", "",
              f"- Only {n} calls, so each number has a wide range (shown above).",
              "- One person (me) made the hand labels, using the same definitions the model was given.",
              "- The transcripts are synthetic, so real-call accuracy may differ."]
    text = "\n".join(lines) + "\n"
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write(text)
    print(text)
    print(f"(Saved as {REPORT})")


if __name__ == "__main__":
    main()