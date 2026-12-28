"""Plant one error in a copy of the raw Illinois rows.

The change must not give itself away: values keep CMS's zero padding, the Medicaid and other parts
still add up to the total, and the national rows (XX) change by the same amount.
"""
import hashlib

CURRENT = """from raw.sdud s join ops.file_versions v using (dataset, version_id)
    where v.recency = 1 and s.year || '-Q' || s.quarter = ?"""


def pick(con, drug: str | None, quarter: str, where: str = "true", largest: bool = False, hidden: bool = False) -> int:
    """Collect the Illinois rows to change in a temporary table called hit."""
    con.execute(f"""
        create or replace temp table hit as
        select s.rowid as id, s.utilization_type, s.ndc, s.year, s.quarter,
            s.units_reimbursed::double as units, s.number_of_prescriptions::bigint as rx,
            s.total_amount_reimbursed::decimal(18, 2) as spend, s.medicaid_amount_reimbursed::decimal(18, 2) as medicaid
        {CURRENT} and s.state = 'IL' and ({where})
            and ({'true' if hidden else "s.suppression_used = 'false'"})
            and ({'true' if drug is None else 's.ndc in (select ndc from main.int_drugs where drug = $drug)'})
        """.replace("= ?", "= $quarter"), {"quarter": quarter} | ({"drug": drug} if drug else {}))
    if largest:
        con.execute("delete from hit where id <> (select id from hit order by spend desc, id limit 1)")
    n = con.execute("select count(*) from hit").fetchone()[0]
    if not n:
        raise ValueError(f"no rows to change for {drug} in {quarter}")
    return n


VALUES = """units_reimbursed = printf('%015.3f', {units}), number_of_prescriptions = printf('%09d', {rx}),
    total_amount_reimbursed = printf('%015.2f', {spend}::double),
    medicaid_amount_reimbursed = printf('%013.2f', {medicaid}::double),
    non_medicaid_amount_reimbursed = printf('%013.2f', ({spend} - {medicaid})::double)"""


def adjust_national(con, sign: int = 1) -> None:
    """Add what changed in Illinois to the matching national rows. hit needs the d_ columns."""
    con.execute("create or replace temp table delta as select utilization_type, ndc, year, quarter, "
                f"{sign} * sum(d_units) as units, {sign} * sum(d_rx) as rx, "
                f"{sign} * sum(d_spend) as spend, {sign} * sum(d_medicaid) as medicaid from hit group by all")
    con.execute("update raw.sdud x set " + VALUES.format(
        units="x.units_reimbursed::double + d.units", rx="(x.number_of_prescriptions::bigint + d.rx)::bigint",
        spend="(x.total_amount_reimbursed::decimal(18, 2) + d.spend)",
        medicaid="(x.medicaid_amount_reimbursed::decimal(18, 2) + d.medicaid)") + """
        from delta d, ops.file_versions v
        where x.state = 'XX' and x.suppression_used = 'false' and v.recency = 1 and d.units is not null
            and (v.dataset, v.version_id) = (x.dataset, x.version_id)
            and (x.utilization_type, x.ndc, x.year, x.quarter) = (d.utilization_type, d.ndc, d.year, d.quarter)""")


def scale(con, drug, quarter, units=1.0, prescriptions=1.0, spend=1.0, **rows) -> None:
    pick(con, drug, quarter, **rows)
    con.execute(f"""
        create or replace temp table hit as
        select *, new_units - units as d_units, new_rx - rx as d_rx, new_spend - spend as d_spend,
            new_medicaid - medicaid as d_medicaid
        from (select *, round(units * {units}, 3) as new_units, greatest(1, round(rx * {prescriptions}))::bigint as new_rx,
                  round(spend::double * {spend}, 2)::decimal(18, 2) as new_spend,
                  round(medicaid::double * {spend}, 2)::decimal(18, 2) as new_medicaid from hit)""")
    con.execute("update raw.sdud s set " + VALUES.format(
        units="h.new_units", rx="h.new_rx", spend="h.new_spend", medicaid="h.new_medicaid")
        + " from hit h where s.rowid = h.id")
    adjust_national(con)


def everything(con) -> None:
    con.execute("create or replace temp table hit as select *, units as d_units, rx as d_rx, spend as d_spend, "
                "medicaid as d_medicaid from hit")


def drop(con, drug, quarter, **rows) -> None:
    pick(con, drug, quarter, hidden=True, **rows)
    everything(con)
    adjust_national(con, -1)
    con.execute("delete from raw.sdud where rowid in (select id from hit)")


def repeat(con, drug, quarter, **rows) -> None:
    pick(con, drug, quarter, **rows)
    everything(con)
    con.execute("insert into raw.sdud select * from raw.sdud where rowid in (select id from hit)")
    adjust_national(con)


def move(con, drug, quarter, to) -> None:
    """Add the drug's largest row to the other drug's largest row, and delete the original."""
    pick(con, to, quarter, largest=True)
    target, ndc = con.execute("select id, ndc from hit").fetchone()
    pick(con, drug, quarter, largest=True)
    everything(con)
    adjust_national(con, -1)
    con.execute("update raw.sdud s set " + VALUES.format(
        units="s.units_reimbursed::double + h.units", rx="(s.number_of_prescriptions::bigint + h.rx)::bigint",
        spend="(s.total_amount_reimbursed::decimal(18, 2) + h.spend)",
        medicaid="(s.medicaid_amount_reimbursed::decimal(18, 2) + h.medicaid)")
        + " from hit h where s.rowid = ?", [target])
    con.execute("delete from raw.sdud where rowid in (select id from hit)")
    con.execute("update hit set ndc = ?", [ndc])
    adjust_national(con)


def revise(con, drug, quarter, **factors) -> None:
    """Keep the data as it is now as an older file version, then change the current one."""
    dataset, version = f"sdud_{quarter[:4]}", hashlib.sha256(quarter.encode()).hexdigest()
    con.execute("""insert into raw.sdud select s.* replace (? as version_id) from raw.sdud s
        join ops.file_versions v using (dataset, version_id) where v.recency = 1 and s.dataset = ?""",
                [version[:12], dataset])
    con.execute("""insert into ops.file_versions by name
        select * replace (? as version_id, ? as sha256, 2 as recency, loaded_at - interval 60 day as loaded_at)
        from ops.file_versions where dataset = ? and recency = 1""", [version[:12], version, dataset])
    scale(con, drug, quarter, **factors)


ACTIONS = {f.__name__: f for f in (scale, drop, repeat, move, revise)}
