"""Answer the test cases with the simple SQL rules, as the score the agent has to beat."""
from pathlib import Path

import duckdb

from agent import rules


def run(root: Path, questions: list[dict]) -> list[dict]:
    answers = []
    for question in questions:
        with duckdb.connect(str(root / question["copy"] / "audit.duckdb"), read_only=True) as con:
            for n in question["numbers"]:
                verdict, cause = rules.answer(con, n["drug"], n["quarter"])
                answers.append({"case": question["case"], "run": 1, **n, "verdict": verdict, "cause": cause,
                                "evidence": [], "cost_usd": 0, "moved_up": False})
    return answers
