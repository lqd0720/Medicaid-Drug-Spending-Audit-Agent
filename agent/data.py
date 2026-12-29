"""The agent's own small database: only what it may see, and only for reading.

It is a copy in memory. The causes suggested by the simple rules are never copied, and the source file is
detached before the agent can ask anything, so no query can reach them.

The insight agent gets the same tables with Illinois's held numbers blanked (approved_only). Other states' numbers
stay: a change that happens everywhere is flagged everywhere, so blanking them would hide that it is real.
"""
import threading
from pathlib import Path

import duckdb

STATE = "IL"
QUARTER = "year({0}) || '-Q' || quarter({0})"
PCT = "round(100 * {}, 1)"

TABLES = {
    "drug_quarters": f"""
        select state, drug, drug_type, quarter, spend::double as spend, units, prescriptions,
            round(price_per_unit, 4) as price_per_unit, round(units_per_prescription, 2) as units_per_prescription,
            round(cost_per_prescription, 2) as cost_per_prescription, round(price_vs_nadac, 3) as price_vs_national,
            row_count, hidden_rows, {PCT.format('spend_change_pct')} as spend_change_pct,
            {PCT.format('prescriptions_change_pct')} as prescriptions_change_pct,
            {PCT.format('price_change_pct')} as price_change_pct, enrollment,
            round(peer_units_per_prescription, 2) as typical_units_per_prescription,
            {QUARTER.format('first_reported')} as first_reported, is_new
        from audit.main.metrics_state_drug_quarter""",
    "illinois_rows": f"""
        select d.drug, s.ndc as drug_code, case s.utilization_type when 'MCOU' then 'managed care' else 'fee-for-service' end as payment_type,
            {QUARTER.format('s.quarter_start')} as quarter, case when s.is_hidden then 'hidden' else 'reported' end as status,
            s.units, s.prescriptions, s.spend::double as spend, round(s.spend / nullif(s.units, 0), 4) as price_per_unit,
            round(n.nadac_per_unit, 4) as national_price,
            case s.version_recency when 1 then 'current' else 'previous' end as file_version
        from audit.main.stg_sdud s join audit.main.int_drugs d using (ndc)
        left join audit.main.stg_nadac n on n.ndc = s.ndc and n.quarter_start = s.quarter_start
        where s.state = '{STATE}'""",
    "state_totals": f"""
        select state, case utilization_type when 'MCOU' then 'managed care' else 'fee-for-service' end as payment_type,
            {QUARTER.format('quarter_start')} as quarter, count(*) as row_count, count(*) filter (is_hidden) as hidden_rows,
            sum(prescriptions) as prescriptions, sum(spend)::double as spend
        from audit.main.stg_sdud where version_recency = 1 group by all""",
    "code_states": f"""
        select ndc as drug_code, {QUARTER.format('quarter_start')} as quarter, count(distinct state) as states_reporting,
            round(max(u.typical_units_per_prescription), 2) as typical_units_per_prescription
        from audit.main.stg_sdud left join audit.main.int_code_units u using (ndc, quarter_start) where version_recency = 1
            and ndc in (select ndc from audit.main.int_drugs where drug <> 'All other drugs') group by all""",
    "drug_list": """
        select drug, listed_name, form, status, note, first_listed, last_listed, is_current,
            since_first_saved_list from audit.main.drug_status""",
    "checks": f"""
        select drug, quarter, check_name, round(observed, 3) as observed, round(typical, 3) as typical,
            round(dollars_affected) as dollars_affected, reason
        from audit.main.flags where state = '{STATE}'""",
}
NOTICES = {
    "notices": f"""
        select doc_id, published, title, url, string_agg(text, chr(10) order by page) as text
        from audit.docs.documents join audit.docs.pages using (doc_id)
        where state = '{STATE}' and is_current group by all""",
    "notice_links": f"select drug, quarter, doc_id, rank from audit.docs.flag_documents where state = '{STATE}'",
}
HELD = f"(select state, drug, quarter from audit.main.number_status where state = '{STATE}' and status = 'held')"
WHOLE = f"(select state, quarter from audit.main.number_status where state = '{STATE}' and held_because = 'whole state')"
NEXT = "case when right(quarter, 1) = '4' then (left(quarter, 4)::int + 1) || '-Q1' else left(quarter, 6) || (right(quarter, 1)::int + 1) end"
CHANGES = ("spend_change_pct", "prescriptions_change_pct", "price_change_pct")
VALUES = ("spend", "units", "prescriptions", "price_per_unit", "units_per_prescription", "cost_per_prescription",
          "price_vs_national", "row_count", "hidden_rows", "typical_units_per_prescription", *CHANGES)
blank = lambda columns: ", ".join(f"{c} = null" for c in columns)
MASK = [
    f"update drug_quarters set {blank(VALUES)} where (state, drug, quarter) in {HELD}",
    # A change that starts from a held number would give the held number away
    f"update drug_quarters set {blank(CHANGES)} where (state, drug, quarter) in (select (state, drug, {NEXT}) from {HELD})",
    f"update illinois_rows set status = 'held', {blank(('units', 'prescriptions', 'spend', 'price_per_unit'))} "
    f"where ('{STATE}', drug, quarter) in {HELD}",
    f"update state_totals set {blank(('row_count', 'hidden_rows', 'prescriptions', 'spend'))} where (state, quarter) in {WHOLE}",
    "delete from checks",  # their reasons quote figures
]
TIMEOUT = 10  # seconds per query


class BadQuery(Exception):
    """The query can't be run. The message is written for the model."""


def open_data(audit_db: Path, notices: bool = True, approved_only: bool = False) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(f"attach '{audit_db}' as audit (read_only)")
    for name, sql in (TABLES | (NOTICES if notices else {})).items():
        con.execute("use audit")  # the source's views name their tables without the database
        con.execute(f"create table memory.main.{name} as {sql}")
    con.execute("use memory")
    for sql in MASK if approved_only else []:
        con.execute(sql)
    con.execute("detach audit")
    con.execute("set enable_external_access = false")
    con.execute("set lock_configuration = true")
    return con


def query(con, sql: str, limit: int = 40) -> tuple[list[str], list[tuple]]:
    """Run one SELECT. Anything else is refused, and so is a query that takes too long."""
    sql = sql.strip().rstrip(";")
    try:
        statements = duckdb.extract_statements(sql)
    except duckdb.Error as e:
        raise BadQuery(str(e).splitlines()[0]) from e
    if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
        raise BadQuery("Only one SELECT is allowed.")
    cur = con.cursor()  # its own connection, so cases can run side by side
    timer = threading.Timer(TIMEOUT, cur.interrupt)
    timer.start()
    try:
        cur.execute(sql)
        return [c[0] for c in cur.description], cur.fetchmany(limit)
    except duckdb.InterruptException as e:
        raise BadQuery("The query took too long. Ask for less.") from e
    except duckdb.Error as e:
        raise BadQuery(str(e).splitlines()[0]) from e
    finally:
        timer.cancel()
        cur.close()
