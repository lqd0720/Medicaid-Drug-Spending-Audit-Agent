"""Answer the test cases with the simple SQL rules, as the score the agent has to beat."""
from pathlib import Path

import duckdb

# The order the checks are listed in flags.sql: values wrong by themselves come first
CHECKS = ["invalid_values", "zero_spend", "cost_per_prescription", "price_vs_nadac", "units_per_prescription",
          "missing_row", "spend_change", "spend_from_nothing", "price_change", "hidden_rows", "state_prescriptions", "revision"]
VERDICT = {"data error": "data error", "real change": "approve", "unclear": "unclear"}


def answer(con, drug: str | None, quarter: str) -> tuple[str, str]:
    """One verdict and cause from all the flags on a number.

    Any sign of a data error wins, then a real change. Within a verdict, the first check in the list
    gives the cause. For a whole state, the verdict covering the most dollars wins.
    """
    return con.execute("""
        with ranked as (
            select drug, rule_cause, rule_code, dollars_affected,
                row_number() over (partition by drug order by
                    case rule_cause when 'data error' then 1 when 'real change' then 2 else 3 end,
                    list_position($checks, check_name)) as r
            from flags where state = 'IL' and quarter = $q and ($d is null or drug = $d))
        select rule_cause, rule_code from ranked where r = 1
        group by all order by sum(dollars_affected) desc limit 1""", {"q": quarter, "d": drug, "checks": CHECKS}).fetchone()


def run(root: Path, questions: list[dict]) -> list[dict]:
    answers = []
    for question in questions:
        with duckdb.connect(str(root / question["copy"] / "audit.duckdb"), read_only=True) as con:
            for n in question["numbers"]:
                cause, code = answer(con, n["drug"], n["quarter"])
                answers.append({"case": question["case"], "run": 1, **n, "verdict": VERDICT[cause], "cause": code,
                                "evidence": [], "cost_usd": 0, "moved_up": False})
    return answers
