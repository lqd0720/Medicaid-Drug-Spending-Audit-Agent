"""Build the test data: python -m evaluation.build [--demo]

Copies the database, plants the errors in the copies, runs the normal pipeline on them and checks
that nothing else changed. Your own data is never touched. Everything goes to data/evaluation/
(or data/demo/), which is not uploaded.
"""
import argparse
import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb

from agent.settings import MIN_APPROVED
from pipeline.config import ROOT
from pipeline.documents import match_flags
from pipeline.load import connect

from .cases import CASES, DEMO, Case
from .plant import ACTIONS

DATA = ROOT / "data"


def copy_data(source: Path, target: Path, decisions: bool = False) -> None:
    """A copy with its own database. The raw files are only read, so they are linked.

    decisions: keep the ones made on the real data. One expires by itself when its number changes, so a planted error never has one."""
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    (target / "raw").symlink_to((source / "raw").resolve())
    shutil.copy(source / "manifest.json", target)
    # On a Mac, cp -c shares the disk space until something changes
    clone = subprocess.run(["cp", "-c", source / "audit.duckdb", target / "audit.duckdb"], capture_output=True)
    if clone.returncode:
        shutil.copyfile(source / "audit.duckdb", target / "audit.duckdb")
    with connect(target) as con:
        if not decisions:  # what was decided on the real data must not answer the test
            con.execute("delete from ops.decisions")
            con.execute("delete from ops.lookups")
        con.execute("delete from ops.audits")
        con.execute("delete from ops.stories")


def flagged(db: Path) -> dict[tuple, set]:
    with duckdb.connect(str(db), read_only=True) as con:
        rows = con.execute("select drug, quarter, list(check_name) from flags where state = 'IL' group by all").fetchall()
    return {(d, q): set(checks) for d, q, checks in rows}


def next_quarter(quarter: str) -> str:
    year, q = int(quarter[:4]), int(quarter[-1])
    return f"{year + q // 4}-Q{q % 4 + 1}"


def build_copy(name: str, cases: list[Case], source: Path, target: Path, demo: bool = False) -> str:
    copy_data(source, target, decisions=demo)
    # A revision goes last, so the older version holds the other planted errors too
    planted = sorted((c for c in cases if c.plant), key=lambda c: c.plant[0] == "revise")
    if planted:
        with duckdb.connect(str(target / "audit.duckdb")) as con:
            for case in planted:
                action, drug, quarter, options = case.plant
                ACTIONS[action](con, drug, quarter, **options)
            # Pages about this copy carry a warning. The agent can't see this table, and it doesn't say what was planted
            con.execute("create or replace table ops.planted as select now() as planted_at")
        run = subprocess.run([sys.executable, "-m", "pipeline.run", "--data-dir", str(target), "--skip-download"],
                             cwd=ROOT, capture_output=True, text=True)
        if run.returncode:
            raise RuntimeError(f"copy {name}: the pipeline failed\n{run.stdout[-1500:]}\n{run.stderr[-1500:]}")
    with duckdb.connect(str(target / "audit.duckdb")) as con:
        match_flags(con)
    said = check_copy(name, cases, flagged(source / "audit.duckdb"), flagged(target / "audit.duckdb"), target)
    return said + (check_demo(cases, target) if demo else "")


def check_demo(cases: list[Case], target: Path) -> str:
    """Stop unless the demo can show everything: each error waits for the agent, and enough is approved for the stories."""
    planted = {(n.drug, n.quarter) for c in cases for n in c.numbers}
    quarter, = {q for _, q in planted}
    with duckdb.connect(str(target / "audit.duckdb"), read_only=True) as con:
        status = dict(con.execute("select drug, status from number_status where state = 'IL' and quarter = ?", [quarter]).fetchall())
        share, = con.execute("select approved_share from dashboard_summary where level = 'state' and quarter = ?", [quarter]).fetchone()
    if wrong := sorted(d for d, _ in planted if status[d] != "held"):
        raise RuntimeError(f"the demo: an old decision still covers {', '.join(wrong)}")
    if share < MIN_APPROVED:
        raise RuntimeError(f"the demo: only {share:.1%} of {quarter} is approved, so the insight agent wouldn't run. Plant the errors in smaller drugs")
    return f"\n  {share:.1%} of {quarter} is approved before the audit, enough for the stories"


def check_copy(name: str, cases: list[Case], before: dict, after: dict, target: Path) -> str:
    """Stop unless the planted errors, and only they, changed the flags."""
    problems, expected = [], set()
    for case in cases:
        for n in case.numbers:
            is_flagged = any(q == n.quarter for _, q in after) if n.drug is None else (n.drug, n.quarter) in after
            if is_flagged != case.flagged:
                problems.append(f"{case.name}: {n.drug} {n.quarter} is {'' if is_flagged else 'not '}flagged")
            if case.plant:  # an error also makes the next, correct quarter look odd
                expected |= {(n.drug, n.quarter), (n.drug, next_quarter(n.quarter))}
        if case.spend:
            with duckdb.connect(str(target / "audit.duckdb"), read_only=True) as con:
                now = con.execute("""select spend_last_quarter / 1e6, spend / 1e6 from metrics_state_drug_quarter
                    where state = 'IL' and drug = ? and quarter = ?""", [case.numbers[0].drug, case.numbers[0].quarter]).fetchone()
            if now is None or any(abs(float(a or 0) - b) > 0.02 + 0.05 * b for a, b in zip(now, case.spend)):
                problems.append(f"{case.name}: spending is now {now}, not {case.spend}. CMS may have revised it; review the answer")
    changed = {n for n in before.keys() | after.keys() if before.get(n) != after.get(n)}
    extra = {(d, q) for d, q in changed if (d, q) not in expected and (None, q) not in expected}
    if any(drug is None for drug, _ in expected):
        # With most of a quarter gone, a small drug can fall under the limit for being followed by name
        with duckdb.connect(str(target / "audit.duckdb"), read_only=True) as con:
            followed = {d for d, in con.execute("select distinct drug from metrics_state_drug_quarter where state = 'IL'").fetchall()}
        extra = {(d, q) for d, q in extra if d in followed}
    if extra:
        problems.append(f"flags also changed for {sorted(extra)[:8]}")
    if problems:
        raise RuntimeError(f"copy {name}:\n  " + "\n  ".join(problems))
    return f"  copy {name}: {len(cases)} cases, {len(changed)} numbers changed their flags, all expected"


def questions(cases: list[Case]) -> list[dict]:
    """What the agent is asked. No type, level or answer, and only numbers the checks held."""
    return sorted(({"case": c.id, "copy": c.copy, "numbers": [{"drug": n.drug, "quarter": n.quarter} for n in c.numbers]}
                   for c in cases if c.flagged), key=lambda x: x["case"])


def build(cases: list[Case], source: Path, target: Path) -> None:
    copies = sorted({c.copy for c in cases})
    with ThreadPoolExecutor(3) as pool:
        jobs = [pool.submit(build_copy, x, [c for c in cases if c.copy == x], source, target / x, cases is DEMO) for x in copies]
        for job in jobs:
            print(job.result())
    (target / "questions.json").write_text(json.dumps(questions(cases), indent=1) + "\n")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--demo", action="store_true", help="build the demo copy, with errors in the latest shown quarter")
    a = p.parse_args()
    try:
        build(DEMO if a.demo else CASES, DATA, DATA / ("demo" if a.demo else "evaluation"))
    except RuntimeError as e:
        print(f"STOPPED: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
