"""Run the audit agent on the test cases. This calls a paid service.

  python -m evaluation.ask --half tune --dry-run            what it would send, and a rough cost. Free
  python -m evaluation.ask --half tune --cases 4            four cases, one run
  python -m evaluation.ask --half tune --no-notices         without official documents
  python -m evaluation.score data/evaluation/runs/<name>/answers.json --half tune

The agent sees a case number, the drug and the quarter. Which copy it works on, and what was planted
in it, stays here.
"""
import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import anthropic

from agent import packet, settings
from agent.data import open_data
from agent.investigate import Budget, investigate, save, system, tools

from .cases import CASES
from .score import DATA

# For the dry run only: digits make short tokens. Replies per case, and tokens per reply with thinking
CHARS_PER_TOKEN, REPLIES, REPLY_TOKENS = 2.5, 4, 1500


def estimate(first_prompt: int, shared: int) -> float:
    """Rough dollars for one case: the prompt is written to the cache once and read back on each reply."""
    _, written, read, out = settings.PRICES[settings.MODEL]
    prompt = (first_prompt + shared) / CHARS_PER_TOKEN
    grown = REPLIES * REPLY_TOKENS
    return (prompt * written + (REPLIES - 1) * (prompt + grown) * read + grown * (written + out)) / 1e6


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--half", choices=("tune", "score"), required=True, help="improve the instructions on tune; use score once, at the end")
    p.add_argument("--cases", type=int, help="only the first few cases")
    p.add_argument("--runs", type=int, default=1, help="how often to repeat each case")
    p.add_argument("--no-notices", action="store_true", help="hide the document library from the agent")
    p.add_argument("--limit", type=float, default=settings.RUN_LIMIT, help="most to spend, in dollars")
    p.add_argument("--dry-run", action="store_true", help="send nothing")
    a = p.parse_args()
    if not (DATA / "questions.json").exists():
        print("Build the test data first: python -m evaluation.build", file=sys.stderr)
        return 1
    half = {c.id for c in CASES if c.half == a.half}
    questions = [q for q in json.loads((DATA / "questions.json").read_text()) if q["case"] in half][:a.cases]
    notices = not a.no_notices
    data = {name: open_data(DATA / name / "audit.duckdb", notices) for name in sorted({q["copy"] for q in questions})}

    if a.dry_run:
        shared, total = len(system(notices)) + len(json.dumps(tools(notices))), 0.0
        for q in questions:
            size = len(packet.text(packet.build(data[q["copy"]], q["case"], q["numbers"], notices)))
            total += estimate(size, shared)
        print(f"{len(questions)} cases, {a.runs} run(s): about ${total * a.runs:.2f} on {settings.MODEL}. A rough guess until it is measured. Nothing was sent.")
        return 0

    client, budget = anthropic.Anthropic(max_retries=4), Budget(a.limit)
    out = DATA / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S")

    answers = []

    def ask(job):
        run, q = job
        if budget.limit == 0:
            return  # the run was stopped: leave the case out instead of recording an answer it never gave
        try:
            r = investigate(client, data[q["copy"]], q["case"], q["numbers"], budget, notices)
        except Exception:
            budget.stop()  # the cases still waiting must not go on spending
            raise
        save(r, out, f"{q['case']}-run{run}")
        print(f"  {q['case']} run {run}: {r.stopped or ', '.join(x['verdict'] for x in r.answers)}  (${r.cost:.4f}, {r.calls} replies)", flush=True)
        # Costs go on the first number, so a case with two isn't counted twice
        found = r.answers or [{**n, "verdict": "unclear", "cause": "no_explanation", "to_person": r.stopped, "agent_verdict": None,
                                 "agent_cause": None, "evidence": []} for n in q["numbers"]]
        answers.extend({"case": q["case"], "run": run, **x, "cost_usd": r.cost if i == 0 else 0, "moved_up": False} for i, x in enumerate(found))

    jobs = [(run, q) for run in range(1, a.runs + 1) for q in questions]
    error = None
    try:
        with ThreadPoolExecutor(settings.PARALLEL) as pool:
            list(pool.map(ask, jobs))
    except Exception as e:  # such as no key. What was answered before it is still saved
        error = f"{type(e).__name__}: {str(e)[:300]}"
        print(f"STOPPED: {error}", file=sys.stderr)
    out.mkdir(parents=True, exist_ok=True)
    settings_used = {"model": settings.MODEL, "effort": settings.EFFORT, "notices": notices, "half": a.half, "cases": len(questions),
                     "runs": a.runs, "cost_usd": budget.spent, "error": error}
    (out / "settings.json").write_text(json.dumps(settings_used, indent=1))
    (out / "answers.json").write_text(json.dumps(answers, indent=1))
    print(f"Spent ${budget.spent:.4f}. Answers: {out / 'answers.json'}")
    return 1 if error else 0


if __name__ == "__main__":
    sys.exit(main())
