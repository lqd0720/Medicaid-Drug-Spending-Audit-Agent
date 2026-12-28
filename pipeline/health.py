"""Step 3: did every file arrive, complete and with the right columns?

"stop" problems end the run. "finding" problems are recorded for the audit
agent, and the run continues, so one bad state doesn't block the rest.
"""
import csv
from pathlib import Path

from .config import COLUMNS, DATASETS
from .download import latest

MIN_SIZE_VS_PREVIOUS = 0.5   # stop if a new version has under half the old rows
MAX_MISSING_SHARE = 0.2      # stop if over 20% of state-quarters are missing
LOW_ROWS = 0.6               # finding if a state-quarter is under 60% of its median
MAX_GAP_SHIFT = 0.03         # finding if the national-vs-states gap moves 3+ points


class HealthStop(Exception):
    """The data is not fit to use; nothing after this step may run."""


def check_files(data_dir: Path, entries: list[dict], datasets=DATASETS) -> None:
    """Before loading: every file is present, whole and has the expected header."""
    problems = []
    for d in datasets:
        entry = latest(entries, d.name)
        path = data_dir / entry["path"] if entry else None
        if not path or not path.exists():
            problems.append(f"{d.name}: file is missing")
            continue
        if path.stat().st_size != entry["bytes"]:
            problems.append(f"{d.name}: file is {path.stat().st_size} bytes, expected {entry['bytes']}")
        with path.open(newline="", encoding="utf-8-sig") as f:
            header = next(csv.reader(f), [])
        if header != COLUMNS[d.kind]:
            missing = [c for c in COLUMNS[d.kind] if c not in header]
            extra = [c for c in header if c not in COLUMNS[d.kind]]
            problems.append(f"{d.name}: columns changed (missing {missing}, unexpected {extra})")
    if problems:
        raise HealthStop("; ".join(problems))


CURRENT_SDUD = """
    create or replace temp table health_sdud as
    select s.state, s.year || '-Q' || s.quarter as quarter, s.dataset,
           s.utilization_type, count(*) as n,
           sum(s.total_amount_reimbursed::decimal(20, 2)) as spend
    from raw.sdud s join ops.file_versions v using (dataset, version_id)
    where v.recency = 1
    group by all"""


def check_loaded(con, run_id: str) -> int:
    """After loading: compare coverage across versions, states and quarters."""
    stops = []
    for dataset, now, before in con.execute("""
        select a.dataset, a.row_count, b.row_count
        from ops.file_versions a
        left join ops.file_versions b on a.dataset = b.dataset and b.recency = 2
        where a.recency = 1 order by 1""").fetchall():
        if now == 0:
            stops.append(f"{dataset}: no rows")
        elif before and now < MIN_SIZE_VS_PREVIOUS * before:
            stops.append(f"{dataset}: {now:,} rows, down from {before:,} in the previous version")

    con.execute(CURRENT_SDUD)
    findings = []

    missing = con.execute("""
        select q.dataset, s.state, q.quarter
        from (select distinct state from health_sdud) s
        cross join (select distinct dataset, quarter from health_sdud) q
        anti join health_sdud h on h.state = s.state and h.quarter = q.quarter
        order by all""").fetchall()
    expected = con.execute(
        "select count(distinct state) * count(distinct quarter) from health_sdud").fetchone()[0]
    if expected and len(missing) > MAX_MISSING_SHARE * expected:
        stops.append(f"{len(missing)} of {expected} state-quarters are missing")
    findings += [("missing_state_quarter", d, s, q, "No rows for this state and quarter")
                 for d, s, q in missing]

    findings += [
        ("low_row_count", d, s, q, f"{t}: {n:,} rows, {n / m:.0%} of this state's median of {m:,.0f}")
        for d, s, q, t, n, m in con.execute("""
            select dataset, state, quarter, utilization_type, n, m from (
                select *, median(n) over (partition by state, utilization_type) as m from health_sdud)
            where n < ? * m order by all""", [LOW_ROWS]).fetchall()]

    # XX rows are CMS's own national totals, so they show when state rows go missing.
    findings += [
        ("national_gap", d, None, q, f"States add up to {1 - g:.1%} of the national total; typical is {1 - m:.1%}")
        for d, q, g, m in con.execute("""
            select dataset, quarter, gap, m from (
                select *, median(gap) over () as m from (
                    select dataset, quarter,
                           1 - sum(spend) filter (state <> 'XX') / sum(spend) filter (state = 'XX') as gap
                    from health_sdud group by all))
            where abs(gap - m) > ? or gap is null order by all""", [MAX_GAP_SHIFT]).fetchall()
        if g is not None]

    con.execute("begin")
    con.execute("delete from ops.health_findings where run_id = ?", [run_id])
    for f in findings:
        con.execute("insert into ops.health_findings values (?, 'finding', ?, ?, ?, ?, ?)", [run_id, *f])
    for s in stops:
        con.execute("insert into ops.health_findings values (?, 'stop', 'file_size', null, null, null, ?)", [run_id, s])
    con.execute("commit")
    if stops:
        raise HealthStop("; ".join(stops))
    return len(findings)
