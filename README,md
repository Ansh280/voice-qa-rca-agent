# Voice AI Call Quality and Root Cause Analysis Agent

An AI pipeline that reads customer-service call transcripts and tags each call with **failure type**, **root cause** and **severity**, then checks how often the AI agrees with a human reviewer.

> **Status: in progress.** The tagging and evaluation parts work and are described below. See "What is not finished" for the rest.

## What it does

1. Generates synthetic customer-service calls (banking, airline and retail) with different outcomes: resolved, escalated, looped and dropped.
2. Stores the calls in a SQLite database.
3. Uses an LLM (via the Groq API) to tag every call with a failure type, a root cause and a severity.
4. Compares the AI tags with tags I labelled by hand and reports how often they match.

## Results so far

| Measure | Result |
|---|---|
| Synthetic calls generated and tagged | 60 |
| Calls I labelled by hand | 20 |
| AI matches my label on failure type | 85% |
| AI matches my label on all four tag fields | 80% |

The full breakdown is in [`evaluation_report.md`](evaluation_report.md).

**Models:** `gpt-oss-120b` tags the calls and `gpt-oss-20b` generates them, both through Groq.

## How it is built

| File | What it does |
|---|---|
| `generate_data.py` | Creates the synthetic call transcripts |
| `setup_db.py` | Creates the SQLite database |
| `labels.py` | Defines the allowed tags (failure types, root causes, severity levels) |
| `llm.py`, `config.py` | LLM client and settings |
| `tag_calls.py` | Sends each call to the LLM and saves the tags |
| `gold_labeling.xlsx`, `gold_labels.py` | My hand labels for 20 calls |
| `evaluate.py` | Compares AI tags with my labels and writes the report |
| `main.py` | Entry point |

## How to run it

1. Install the packages: `pip install -r requirements.txt`
2. Create a free Groq API key and put it in a `.env` file in the project folder. Never commit this file. It is already in `.gitignore`.
3. Run the steps in order:
   - `python setup_db.py`
   - `python generate_data.py`
   - `python tag_calls.py`
   - `python evaluate.py`

## Limits you should know about

- **The calls are synthetic.** They were written by an AI model, not recorded from real customers. Real calls are messier.
- **The test is small.** Only 20 calls were labelled by hand, and I was the only labeller. 85% on 20 calls is a first check, not a proof of accuracy.
- **The tagger and the data generator come from the same model family.** This can make the results look better than they would on real calls.

## What is not finished

- Trend reports in SQL (how often each failure happens, week-over-week change, where customers drop off).
- An endpoint that takes a plain-English question and answers it from the trend data.
- More hand-labelled calls and a second labeller to check agreement.

## Why I built it

I wanted to practise the work of a call quality analyst: checking whether an AI agent handled a call well, finding why calls fail, and measuring whether the AI's own judgement can be trusted.

## Author

Ansh Kundu | [LinkedIn](https://linkedin.com/in/ansh-kundu-1b5504292) | [GitHub](https://github.com/Ansh280)
