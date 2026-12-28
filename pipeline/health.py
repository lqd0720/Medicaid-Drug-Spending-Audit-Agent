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
MAX_ENROLLMENT_MOVE = 0.2    # finding if a state's enrollment moves over 20% in a month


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


# All drugs, because the state totals use them too. GLP-1 rows are also checked in dbt, where they hold numbers.
BAD_ROWS = """
    with rows as (
        select s.* from raw.sdud s join ops.file_versions v using (dataset, version_id) where v.recency = 1
    ), problems as (
        select dataset, 'a drug code that is not 11 digits' as what, count(*) as n
        from rows where not coalesce(regexp_full_match(ndc, '[0-9]{11}'), false) group by all
        union all
        select dataset, 'negative or blank amounts', count(*) from rows
        where suppression_used = 'false' and not coalesce(least(units_reimbursed::double,
            number_of_prescriptions::double, total_amount_reimbursed::double) >= 0, false) group by all
        union all
        select dataset, 'the same state, drug, quarter and payment type as another row', sum(copies - 1) from (
            select dataset, count(*) as copies from rows
            group by dataset, state, ndc, quarter, utilization_type having copies > 1) group by all
        union all
        select n.dataset, 'a national price that is blank, zero or negative', count(*)
        from raw.nadac n join ops.file_versions v using (dataset, version_id)
        where v.recency = 1 and not coalesce(try_cast(n.nadac_per_unit as double) > 0, false) group by all
    )
    select dataset, n, what from problems where n > 0 order by all"""

# Enrollment only feeds the per-person metric, so a jump is recorded but holds no spending.
ENROLLMENT_MOVES = """
    with months as (
        select e.state_abbreviation as state, strptime(e.reporting_period, '%Y%m')::date as month,
               try_cast(e.total_medicaid_enrollment as double) as people
        from raw.enrollment e join ops.file_versions v using (dataset, version_id)
        where v.recency = 1 and people is not null
        qualify row_number() over (partition by state, month order by e.preliminary_or_updated = 'U' desc) = 1
    ), moves as (
        select state, month, people,
               people / nullif(lag(people) over (partition by state order by month), 0) - 1 as move
        from months
    )
    select state, year(month) || '-Q' || quarter(month), strftime(month, '%Y-%m'), people, move
    from moves
    where (people = 0 or abs(move) > ?) and month >= (select make_date(min(left(quarter, 4))::int, 1, 1) from health_sdud)
    order by state, month"""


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

    # A wrong year or quarter would put spending in the wrong place, so nothing can be trusted.
    for dataset, n in con.execute("""
        select dataset, count(*) from raw.sdud join ops.file_versions v using (dataset, version_id)
        where v.recency = 1 and (year is distinct from right(dataset, 4)
                                 or coalesce(quarter, '') not in ('1', '2', '3', '4'))
        group by 1 order by 1""").fetchall():
        stops.append(f"{dataset}: {n:,} rows have the wrong year or an invalid quarter")
    if stops:
        return finish(con, run_id, [], stops)

    con.execute(CURRENT_SDUD)
    findings = [("bad_rows", d, None, None, f"{n:,} rows with {what}")
                for d, n, what in con.execute(BAD_ROWS).fetchall()]
    findings += [
        ("enrollment_change", "enrollment", s, q,
         f"Enrollment is reported as 0 ({month}); treated as missing" if people == 0
         else f"Enrollment moved {move:+.0%} from the month before ({month})")
        for s, q, month, people, move in con.execute(ENROLLMENT_MOVES, [MAX_ENROLLMENT_MOVE]).fetchall()]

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

    return finish(con, run_id, findings, stops)


def finish(con, run_id: str, findings: list[tuple], stops: list[str]) -> int:
    """Record what was found, then stop the run if anything is serious enough."""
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
