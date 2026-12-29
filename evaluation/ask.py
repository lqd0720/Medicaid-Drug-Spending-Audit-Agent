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
from datetime import datetime
from pathlib import Path

import anthropic
import duckdb

from agent import rules, settings
from agent.data import open_data
from agent.investigate import Budget, Job, estimate, review

from .cases import CASES
from .score import DATA


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--half", choices=("tune", "score"), required=True, help="improve the instructions on tune; use score once, at the end")
    p.add_argument("--cases", type=int, help="only the first few cases")
    p.add_argument("--only", help="only these cases, such as c07,c12")
    p.add_argument("--runs", type=int, default=1, help="how often to repeat each case")
    p.add_argument("--no-notices", action="store_true", help="hide the document library from the agent")
    p.add_argument("--limit", type=float, default=settings.RUN_LIMIT, help="most to spend, in dollars")
    p.add_argument("--dry-run", action="store_true", help="send nothing")
    a = p.parse_args()
    if not (DATA / "questions.json").exists():
        print("Build the test data first: python -m evaluation.build", file=sys.stderr)
        return 1
    half = {c.id for c in CASES if c.half == a.half}
    questions = [q for q in json.loads((DATA / "questions.json").read_text()) if q["case"] in half and (not a.only or q["case"] in a.only.split(","))][:a.cases]
    notices = not a.no_notices
    data = {name: open_data(DATA / name / "audit.duckdb", notices) for name in sorted({q["copy"] for q in questions})}

    said = {}
    for q in questions:
        with duckdb.connect(str(DATA / q["copy"] / "audit.duckdb"), read_only=True) as con:
            said[q["case"]] = [rules.answer(con, n["drug"], n["quarter"]) for n in q["numbers"]]
    jobs = [Job(f"{q['case']}-run{run}", data[q["copy"]], q["case"], q["numbers"], said[q["case"]]) for run in range(1, a.runs + 1) for q in questions]
    if a.dry_run:
        print(f"{len(questions)} cases, {a.runs} run(s): {estimate(jobs, notices)}")
        return 0

    budget, answers = Budget(a.limit), []
    out = DATA / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S")

    def done(job: Job, r) -> None:
        run = int(job.name.rsplit("run", 1)[1])
        up = ", second look" if any(x["moved_up"] for x in r.answers) else ""
        print(f"  {job.case} run {run}: {r.stopped or ', '.join(x['verdict'] for x in r.answers)}{up}  (${r.cost:.4f}, {r.calls} replies)", flush=True)
        # Costs go on the first number, so a case with two isn't counted twice
        found = r.answers or [{**n, "verdict": "unclear", "cause": "no_explanation", "to_person": r.stopped, "agent_verdict": None,
                               "agent_cause": None, "evidence": [], "moved_up": False} for n in job.numbers]
        answers.extend({"case": job.case, "run": run, **x, "cost_usd": r.cost if i == 0 else 0} for i, x in enumerate(found))

    error = review(anthropic.Anthropic(max_retries=4), jobs, budget, notices, out, done)
    if error:  # what was answered before it is still saved
        print(f"STOPPED: {error}", file=sys.stderr)
    out.mkdir(parents=True, exist_ok=True)
    settings_used = {"first": vars(settings.FIRST), "second": vars(settings.SECOND), "max_second": settings.MAX_SECOND, "notices": notices, "half": a.half, "cases": len(questions),
                     "runs": a.runs, "cost_usd": budget.spent, "error": error}
    (out / "settings.json").write_text(json.dumps(settings_used, indent=1))
    (out / "answers.json").write_text(json.dumps(answers, indent=1))
    print(f"Spent ${budget.spent:.4f}. Answers: {out / 'answers.json'}")
    return 1 if error else 0


if __name__ == "__main__":
    sys.exit(main())
