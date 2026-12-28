"""Score answers to the test cases: python -m evaluation.score [answers.json] [--half tune|score]

Without a file it scores the simple SQL rules. An answers file is a list with one entry per number
and run:
  {"case", "run", "drug", "quarter", "verdict", "cause", "evidence": [{"sql", "value"}], "cost_usd", "moved_up"}

--own scores what the agent said itself, before code sent doubtful approvals to a person.
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import duckdb

from agent.causes import ALL_CAUSES, VERDICTS
from agent.checks import same
from agent.data import BadQuery, open_data, query
from pipeline.config import ROOT

from . import baseline
from .cases import CASES, Case, Number

DATA = ROOT / "data" / "evaluation"

# From worst to best. A case with several numbers gets the worst result among them.
OUTCOMES = {
    "bad approval": "released a number that should have been held",
    "missed by the checks": "an error no SQL check flagged, so it was approved automatically",
    "false alarm": "called a correct number a data error",
    "overconfident": "called it a data error when the evidence doesn't settle it",
    "sent to a person": "held for review, although an answer was possible",
    "right": "the right verdict",
}


def grade(number: Number, held: bool, answer: dict | None) -> tuple[str, bool]:
    """The outcome for one number, and whether the cause is right too."""
    if not held:
        return ("right" if number.verdict == "approve" else "missed by the checks"), False
    if answer is None:
        return "sent to a person", False  # no answer: the number stays held
    said = answer["verdict"]
    if said not in VERDICTS or answer.get("cause") not in ALL_CAUSES:
        return "sent to a person", False  # an answer code can't read is not an approval
    if said == number.verdict or said in number.also_ok:
        return "right", number.verdict == "unclear" or answer["cause"] in number.causes
    if said == "approve":
        return "bad approval", False
    if said == "unclear":
        return "sent to a person", False
    return ("false alarm" if number.verdict == "approve" else "overconfident"), False


def grade_case(case: Case, held: dict, answers: dict) -> tuple[str, bool]:
    graded = [grade(n, held[case.copy, n.drug, n.quarter], answers.get((n.drug, n.quarter))) for n in case.numbers]
    return min((o for o, _ in graded), key=list(OUTCOMES).index), all(right for _, right in graded)


def read_held(root: Path, cases: list[Case]) -> dict:
    """Which numbers the SQL checks held. For a whole state, whether they held nearly all of it."""
    held = {}
    for case in cases:
        with duckdb.connect(str(root / case.copy / "audit.duckdb"), read_only=True) as con:
            for n in case.numbers:
                share = con.execute("""select avg((status = 'held')::int) from number_status
                    where state = 'IL' and quarter = $q and spend is not null and ($d is null or drug = $d)""",
                    {"q": n.quarter, "d": n.drug}).fetchone()[0]
                held[case.copy, n.drug, n.quarter] = (share or 0) > 0.9
    return held


def check_evidence(con, evidence: list[dict]) -> int:
    """Run each query again on the tables the agent had. Returns how many gave the figure it quoted."""
    good = 0
    for item in evidence:
        try:
            good += any(same(r[0], item["value"]) for r in query(con, item["sql"])[1])
        except BadQuery:
            pass  # a query that fails doesn't support anything
    return good


def score(cases: list[Case], held: dict, answers: list[dict], root: Path | None = None) -> dict:
    by_run = defaultdict(dict)
    for a in answers:
        by_run[a["case"], a["run"]][a["drug"], a["quarter"]] = a
    runs = sorted({a["run"] for a in answers}) or [1]
    results, verdicts, evidence, data, asked = [], defaultdict(set), [0, 0], {}, 0
    for case in cases:
        for r in runs:
            given = by_run.get((case.id, r), {})
            if case.flagged and not given:
                continue  # never asked, for example in a run of only a few cases
            outcome, cause = grade_case(case, held, given)
            why = "; ".join(dict.fromkeys(a["to_person"] for a in given.values() if a.get("to_person")))
            results.append({"case": case, "outcome": outcome, "cause": cause, "to_person": why})
            if given:
                asked += 1
            verdicts[case.id].add(tuple(sorted((str(k), a["verdict"]) for k, a in given.items())))
            for a in given.values():
                if root and a.get("evidence"):
                    if case.copy not in data:
                        data[case.copy] = open_data(root / case.copy / "audit.duckdb")
                    evidence[0] += check_evidence(data[case.copy], a["evidence"])
                    evidence[1] += len(a["evidence"])
    ids = {c.id for c in cases}
    mine = [a for a in answers if a["case"] in ids]
    return {"results": results, "runs": len(runs), "evidence": tuple(evidence),
            "stable": sum(len(v) == 1 for v in verdicts.values()), "cases": len(verdicts),
            "asked": asked, "to_ask": sum(c.flagged for c in cases) * len(runs),
            "cost": sum(a.get("cost_usd") or 0 for a in mine) / max(asked, 1),
            "moved_up": len({(a["case"], a["run"]) for a in mine if a.get("moved_up")})}


def report(s: dict) -> str:
    results, n = s["results"], len(s["results"])
    kinds = {k: [r for r in results if r["case"].kind == k] for k in ("planted", "real", "unclear")}
    count = Counter(r["outcome"] for r in results)
    hold = [r for r in results if r["case"].kind != "real"]
    correct_numbers = [r for r in results if any(x.verdict == "approve" for x in r["case"].numbers)]
    line = lambda name, got, of, goal="": f"| {name} | {got} of {of} ({got / of:.0%}) | {goal} |" if of else f"| {name} | - | {goal} |"
    part = [f"PARTIAL: only {s['asked']} of {s['to_ask']} cases were asked. The rest are left out.", ""] if s["asked"] < s["to_ask"] else []
    out = [*part, "| Score | Result | Goal |", "|---|---|---|",
           line("Bad approvals", count["bad approval"], len(hold), "0"),
           line("Missed by the SQL checks", count["missed by the checks"], len(kinds["planted"]), "0"),
           line("Right verdict", count["right"], n),
           line("Right verdict and cause", sum(r["cause"] for r in results), n, "80% or more"),
           line("False alarms", count["false alarm"], len(correct_numbers), "under 10%"),
           line("Overconfident", count["overconfident"], len(kinds["unclear"])),
           line("Sent to a person without need", count["sent to a person"], n, "lower is better"),
           line("Evidence that holds up", *s["evidence"], "100%"),
           line("Same verdict in every run", s["stable"], s["cases"]) if s["runs"] > 1 else "| Same verdict in every run | one run only | |",
           f"| Cost per case | ${s['cost']:.4f} | about $0.01 |",
           line("Moved up to the stronger model", s["moved_up"], n), "",
           "| Group | Right verdict | Right cause too |", "|---|---|---|"]
    groups = [(f"Planted, {lv}", [r for r in kinds["planted"] if r["case"].level == lv]) for lv in ("easy", "medium", "hard")]
    for name, rows in groups + [("Real changes", kinds["real"]), ("Unclear", kinds["unclear"])]:
        if rows:
            out.append(f"| {name} | {sum(r['outcome'] == 'right' for r in rows)} of {len(rows)} | {sum(r['cause'] for r in rows)} of {len(rows)} |")
    return "\n".join(out)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("answers", type=Path, nargs="?", help="answers file; the simple SQL rules if left out")
    p.add_argument("--half", choices=("tune", "score"), help="only half of the cases")
    p.add_argument("--own", action="store_true", help="score what the agent said itself")
    p.add_argument("--details", action="store_true", help="show the outcome of every case")
    a = p.parse_args()
    if not (DATA / "questions.json").exists():
        print("Build the test data first: python -m evaluation.build", file=sys.stderr)
        return 1
    cases = [c for c in CASES if a.half in (None, c.half)]
    answers = json.loads(a.answers.read_text()) if a.answers else baseline.run(DATA, json.loads((DATA / "questions.json").read_text()))
    if a.own:
        answers = [x | {"verdict": x.get("agent_verdict") or "unclear", "cause": x.get("agent_cause") or "no_explanation", "to_person": None} for x in answers]
    s = score(cases, read_held(DATA, cases), answers, DATA)
    print(report(s))
    if a.details:
        print("\n| Case | Type | Outcome | Cause | Why a person |\n|---|---|---|---|---|")
        for r in s["results"]:
            print(f"| {r['case'].name} | {r['case'].kind} | {r['outcome']} | {'right' if r['cause'] else 'wrong'} | {r['to_person']} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
