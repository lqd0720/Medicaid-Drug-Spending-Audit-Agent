"""Review Illinois's held numbers: python -m agent.run [--dry-run] [--again DRUG]. This calls a paid service.

It takes, largest first: any whole quarter that is held, the held numbers of the newest other quarter, and
held numbers from the year before that belong to the drugs that moved most. A number that already has a
valid decision is skipped, so running it again on the same data costs nothing. When it finishes, the insight
agent writes its stories (python -m agent.insight). --again reviews what the
agent decided about a drug once more; it never touches a person's decision. Every run also puts the agent's
earlier approvals through the code checks again, for free.

All the held quarters of one drug are one case, because they often have one story.
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import anthropic
import duckdb

from pipeline.config import FOCUS_STATE, ROOT
from pipeline.load import connect
from pipeline.run import run_dbt

from . import rules, settings
from .checks import approval_problem
from .data import open_data
from .investigate import Budget, Job, Result, estimate, review
from .packet import Number

WHOLE_STATE = """select md5(string_agg(fingerprint, '' order by drug)) from number_status where state = ? and quarter = ?"""


def newest_quarter(con) -> str:
    """The newest quarter that isn't held as a whole."""
    return con.execute("""select max(quarter) from (select quarter from number_status where state = ?
        group by 1 having count(*) filter (held_because = 'whole state') = 0)""", [FOCUS_STATE]).fetchone()[0]


def whole_quarters(con, after: str) -> dict[str, dict]:
    """Later quarters held as a whole: their fingerprint and the decision on them, if there is a valid one."""
    out = {}
    for q, in con.execute("select distinct quarter from number_status where state = ? and quarter > ? and held_because = 'whole state' order by 1",
                          [FOCUS_STATE, after]).fetchall():
        mark, = con.execute(WHOLE_STATE, [FOCUS_STATE, q]).fetchone()
        found = con.execute("""select verdict, cause, decided_by, model from ops.decisions where state = ? and drug is null and quarter = ? and fingerprint = ?
            order by decided_by = 'person' desc, decided_at desc limit 1""", [FOCUS_STATE, q, mark]).fetchone()
        out[q] = {"fingerprint": mark, "verdict": found and found[0], "cause": found and found[1], "decided_by": found and found[2], "model": found and found[3]}
    return out


def top_changes(con, quarter: str) -> list[str]:
    """The drugs that moved most in a year, as reported, whether or not the numbers are approved yet."""
    return [d for d, in con.execute("""
        select name from dashboard_summary where level = 'drug' and quarter = ? and name <> 'All other drugs' and reported_change_from_last_year is not null
        qualify least(row_number() over (order by reported_change_from_last_year, name), row_number() over (order by reported_change_from_last_year desc, name)) <= ?
        order by name""", [quarter, settings.TOP_CHANGES]).fetchall()]


def to_review(con, quarter: str, again: list[str] = []) -> list[dict]:
    """The held numbers without a valid decision, each with its fingerprint. again: drugs whose agent decisions don't count."""
    whole = [{"drug": None, "quarter": q, "fingerprint": x["fingerprint"]} for q, x in whole_quarters(con, quarter).items() if x["verdict"] is None]
    rows = con.execute("""
        select s.drug, s.quarter, s.fingerprint from number_status s join metrics_state_drug_quarter m using (state, drug, quarter)
        where s.state = $state and (s.held_because = 'not reviewed'
            and (s.quarter = $quarter or (list_contains($top::varchar[], s.drug) and s.quarter < $quarter
                 and s.quarter_start >= (select max(quarter_start) from number_status where quarter = $quarter) - interval 1 year))
            or list_contains($again::varchar[], s.drug) and s.decided_by = 'agent' and coalesce(s.held_because, '') <> 'whole state')
        order by greatest(coalesce(m.spend, 0), coalesce(m.spend_last_quarter, 0)) desc, s.drug, s.quarter""",
        {"state": FOCUS_STATE, "quarter": quarter, "top": top_changes(con, quarter), "again": again}).fetchall()
    return whole + [dict(zip(("drug", "quarter", "fingerprint"), r)) for r in rows]


def outdated(con, data) -> list[tuple[int, str]]:
    """The agent's approvals that no longer pass the code checks, because a check became stricter: the row and why."""
    found = con.execute("""select d.rowid, d.drug, d.quarter, d.cause, d.other_drug, d.notices from number_status s join ops.decisions d using (state, drug, quarter, fingerprint)
        where s.state = ? and s.decided_by = 'agent' and s.verdict = 'approve' and d.decided_by = 'agent'
        qualify row_number() over (partition by d.drug, d.quarter order by d.decided_at desc) = 1""", [FOCUS_STATE]).fetchall()
    said = ((row, Number("n1", drug, quarter), {"cause": cause, "other_drug": other, "notices": json.loads(notices)})
            for row, drug, quarter, cause, other, notices in found)
    return [(row, why) for row, number, finding in said if (why := approval_problem(data, number, finding))]


def by_drug(numbers: list[dict], said: list[tuple]) -> list[tuple[list[dict], list[tuple]]]:
    """One case per drug, its quarters in order. A whole quarter is a case of its own. said: what the simple rules say."""
    cases = {}
    for n, rule in sorted(zip(numbers, said), key=lambda x: x[0]["quarter"]):
        cases.setdefault(n["drug"] or n["quarter"], []).append((n, rule))
    first = [n["drug"] or n["quarter"] for n in numbers]  # keeps the largest first
    return [tuple(map(list, zip(*cases[name]))) for name in dict.fromkeys(first)]


def save_decisions(data_dir: Path, run_id: str, marks: dict, numbers: list[dict], result: Result) -> None:
    """Keep every answer. A case that ended without one goes to a person, so it isn't paid for again."""
    if result.try_again:
        return
    answers = result.answers or [{**n, "verdict": "unclear", "cause": "no_explanation", "to_person": result.stopped} for n in numbers]
    with connect(data_dir) as con:
        for x in answers:
            con.execute("""insert into ops.decisions by name select 'agent' as decided_by, ? as state, ? as drug, ? as quarter, ? as fingerprint,
                    ? as verdict, ? as cause, ? as other_drug, ? as official, ? as evidence, ? as notices, ? as explanation, ? as to_person,
                    ? as agent_verdict, ? as agent_cause, ? as model, ? as run_id""",
                [FOCUS_STATE, x["drug"], x["quarter"], marks[x["drug"], x["quarter"]], x["verdict"], x["cause"], x.get("other_drug") or None,
                 x.get("official", False), json.dumps(x.get("evidence", [])), json.dumps(x.get("notices", [])), x.get("explanation"), x["to_person"],
                 x.get("agent_verdict"), x.get("agent_cause"), x.get("model", settings.FIRST.id), run_id])


def run(data_dir: Path, limit: float, dry_run: bool = False, quarter: str | None = None, again: list[str] = []) -> int:
    db = data_dir / "audit.duckdb"
    with duckdb.connect(str(db), read_only=True) as con:
        last = con.execute("select status from ops.runs order by started_at desc limit 1").fetchone()
        if last != ("complete",):
            print("STOPPED: the last pipeline run didn't finish, so no agent starts", file=sys.stderr)
            return 1
        quarter = quarter or newest_quarter(con)
        numbers = to_review(con, quarter, again)
        if missing := set(again) - {n["drug"] for n in numbers}:
            print(f"STOPPED: the agent has no decision to review again for {', '.join(sorted(missing))}", file=sys.stderr)
            return 1
        said = [rules.answer(con, n["drug"], n["quarter"]) for n in numbers]
        data = open_data(db)
        old = outdated(con, data)
    marks = {(n["drug"], n["quarter"]): n.pop("fingerprint") for n in numbers}
    jobs = [Job(f"c{i:03d}", data, f"c{i:03d}", ns, rs) for i, (ns, rs) in enumerate(by_drug(numbers, said), 1)]
    if dry_run:
        for job in jobs:
            print(f"  {job.numbers[0]['drug'] or 'All drugs'}: {', '.join(n['quarter'] for n in job.numbers)}")
        print(f"{len(old)} earlier approvals no longer pass the code checks and go to a person")
        print(f"{quarter}: {len(jobs)} cases to review with {len(numbers)} numbers, {estimate(jobs, True)}")
        return 0

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    with connect(data_dir) as con:
        con.execute("insert into ops.audits by name select ? as run_id, ? as quarter, now() as started_at, 'running' as status, ? as model", [run_id, quarter, f"{settings.FIRST.id}, {settings.SECOND.id}"])
        for row, why in old:  # a new decision, so the old one stays on record
            drug, q = con.execute("""insert into ops.decisions by name select * replace (now() as decided_at, 'unclear' as verdict, 'no_explanation' as cause,
                ? as to_person, ? as run_id) from ops.decisions where rowid = ? returning drug, quarter""", [why, run_id, row]).fetchone()
            print(f"  {drug}, {q}: approved before, now for a person: {why}")
    budget, left, broken = Budget(limit), [], []

    def done(job: Job, r: Result) -> None:
        save_decisions(data_dir, run_id, marks, job.numbers, r)
        if r.try_again:
            left.append(job)
            if "unavailable" in r.stopped:
                broken.append(job)
        for i, n in enumerate(job.numbers):
            print(f"  {n['drug'] or 'All drugs'}, {n['quarter']}: {r.stopped or r.answers[i]['verdict']}" + (f"  (${r.cost:.4f})" if i == 0 else ""), flush=True)

    error = review(anthropic.Anthropic(max_retries=4), jobs, budget, True, data_dir / "audits" / run_id, done) if jobs else None
    if not error and broken:
        error = f"the service was unavailable for {len(broken)} cases. Run it again: decided cases are not repeated"
    status = "failed" if error else "complete"  # cases left at the spending limit just stay held
    run_dbt(data_dir, "number_status+")
    with connect(data_dir) as con:
        con.execute("update ops.audits set finished_at = now(), status = ?, detail = ?, cases = ?, cost_usd = ? where run_id = ?",
                    [status, error or (f"{len(left)} cases left for the next run" if left else None), len(jobs), budget.spent, run_id])
        counts = con.execute("select coalesce(held_because, status), count(*) from number_status where state = ? and quarter = ? group by 1 order by 2 desc",
                             [FOCUS_STATE, quarter]).fetchall()
        waiting, = con.execute("select count(*) from number_status where state = ? and held_because = 'needs a person'", [FOCUS_STATE]).fetchone()
    print(f"{quarter}: " + ", ".join(f"{n} {name}" for name, n in counts) + f". Spent ${budget.spent:.4f}; {len(left)} cases left for the next run")
    if waiting:
        print(f"{waiting} numbers wait for you: python -m agent.human")
    if error:
        print(f"STOPPED: {error}", file=sys.stderr)
    return 1 if status == "failed" else 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", type=Path, default=ROOT / "data")
    p.add_argument("--quarter", help="such as 2026-Q1; the newest one that isn't held as a whole if left out")
    p.add_argument("--limit", type=float, default=settings.RUN_LIMIT, help="most to spend, in dollars")
    p.add_argument("--dry-run", action="store_true", help="list the cases and send nothing")
    p.add_argument("--again", metavar="DRUG", action="append", default=[], help="review what the agent decided about this drug once more. Can be repeated")
    a = p.parse_args()
    code = run(a.data_dir, a.limit, a.dry_run, a.quarter, a.again)
    if not a.dry_run:
        if code == 0:  # the insight agent starts only after a finished audit, with what is left of the limit
            from . import insight
            with duckdb.connect(str(a.data_dir / "audit.duckdb"), read_only=True) as con:
                spent, = con.execute("select coalesce(cost_usd, 0) from ops.audits order by started_at desc limit 1").fetchone()
            insight.run(a.data_dir, a.limit - spent)
        from report.build import refresh  # here, because the report reads results through this module
        refresh(a.data_dir)
    return code


if __name__ == "__main__":
    sys.exit(main())
