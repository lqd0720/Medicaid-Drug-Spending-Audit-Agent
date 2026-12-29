"""The demo's answer key beside what the system found: python -m evaluation.reveal

Run it after the audit agent has reviewed the demo copy. It asks no model, so it is free.
"""
import argparse
import sys
from pathlib import Path

import duckdb

from agent import rules
from agent.causes import ALL_CAUSES
from pipeline.config import FOCUS_STATE, ROOT

from .cases import DEMO, Case


def compare(root: Path, cases: list[Case] = DEMO) -> list[dict]:
    """For each planted number: the key, the simple rules' answer, and the agent's own answer, or None if it gave none."""
    out = []
    for case in cases:
        with duckdb.connect(str(root / case.copy / "audit.duckdb"), read_only=True) as con:
            for n in case.numbers:
                key = [FOCUS_STATE, n.drug, n.quarter]
                status, = con.execute("select status from number_status where state = ? and drug = ? and quarter = ?", key).fetchone()
                agent = con.execute("""select agent_verdict, agent_cause from ops.decisions d
                    where state = ? and drug = ? and quarter = ? and decided_at > (select max(planted_at) from ops.planted)
                    order by decided_at desc limit 1""", key).fetchone()
                out.append({"name": case.name, "drug": n.drug, "quarter": n.quarter, "held": status == "held", "rules": rules.answer(con, n.drug, n.quarter),
                            "agent": agent, "right": agent is not None and agent[0] == n.verdict and agent[1] in n.causes})
    return out


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dir", type=Path, default=ROOT / "data" / "demo")
    found = compare(p.parse_args().dir)
    said = lambda a: "no answer yet" if a is None else f"{a[0]}: {ALL_CAUSES.get(a[1], a[1])}"
    for r in found:
        print(f"{r['drug']}, {r['quarter']}\n  Planted: {r['name']}\n  Agent:   {said(r['agent'])}{'  <- right' if r['right'] else ''}"
              f"\n  Rules:   {said(r['rules'])}\n  {'Held back' if r['held'] else 'RELEASED'}\n")
    print(f"{sum(r['right'] for r in found)} of {len(found)} found with the right cause. {sum(not r['held'] for r in found)} released.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
