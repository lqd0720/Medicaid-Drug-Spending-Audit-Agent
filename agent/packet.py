"""The evidence code gathers for a case before the model sees it.

Every table keeps its query and has a unique label in its first column. A figure the agent cites is one
cell, so code can look it up again.
"""
import re
from dataclasses import dataclass, field

from .data import STATE, query


@dataclass
class Table:
    id: str
    title: str
    sql: str
    columns: list[str]
    rows: list[tuple]
    numbers: tuple[str, ...] = ()  # which of the case's numbers it is about; empty for the agent's own queries
    drug: str | None = None  # for the insight agent: the drug every row is about
    span: str = "quarter"  # for the insight agent: what its changes are measured against, a quarter or a year earlier

    def text(self) -> str:
        if not self.rows:
            return f"## {self.id}. {self.title}\n(nothing)"
        lines = [" | ".join("" if v is None else plain(v) for v in row) for row in self.rows]
        return "\n".join([f"## {self.id}. {self.title}", " | ".join(self.columns), *lines])


def plain(v) -> str:
    return f"{v + 0.0:.10g}" if isinstance(v, float) else str(v)  # + 0.0 turns -0 into 0


@dataclass
class Number:
    id: str  # n1, n2: how the agent refers to it
    drug: str | None  # None means every drug in the state
    quarter: str


@dataclass
class Case:
    id: str
    numbers: list[Number]
    tables: dict[str, Table] = field(default_factory=dict)


def quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def shift(quarter: str, by: int) -> str:
    n = int(quarter[:4]) * 4 + int(quarter[-1]) - 1 + by
    return f"{n // 4}-Q{n % 4 + 1}"


def add(con, case: Case, title: str, sql: str, numbers: tuple[str, ...] = (), prefix: str = "T", limit: int = 40) -> Table:
    columns, rows = query(con, sql, limit)
    n = 1 + sum(t.startswith(prefix) for t in case.tables)
    table = Table(f"{prefix}{n}", title, sql.strip().rstrip(";"), columns, rows, numbers)
    case.tables[table.id] = table
    return table


def by_payment_type(columns: str) -> str:
    return ", ".join(columns.format(t=t, n=t.replace("-", "_").replace(" ", "_")) for t in ("managed care", "fee-for-service"))


def history(con, case: Case, drug: str, ids: tuple[str, ...]) -> None:
    add(con, case, f"{drug} in Illinois, every quarter. typical_ columns are the middle state of all states. "
        "typical_units_per_prescription is what other states have for the same drug codes, in Illinois's mix. "
        "price_change compares the same products. price_vs_national is 1 when Illinois pays the national average cost", f"""
        with typical as (
            select quarter, median(spend_change_pct) as spend_change, median(price_change_pct) as price_change,
                median(price_vs_national) as price_nat
            from drug_quarters where drug = {quote(drug)} group by quarter)
        select quarter, round(spend / 1e6, 3) as spend_millions, prescriptions, units_per_prescription,
            typical_units_per_prescription, price_per_unit, price_change_pct,
            round(price_change, 1) as typical_price_change_pct, price_vs_national, round(price_nat, 3) as typical_price_vs_national,
            spend_change_pct, round(spend_change, 1) as typical_spend_change_pct, row_count, hidden_rows
        from drug_quarters join typical using (quarter)
        where state = '{STATE}' and drug = {quote(drug)} order by quarter""", ids)
    split = by_payment_type("sum(prescriptions) filter (where payment_type = '{t}') as {n}_prescriptions, "
                            "round(sum(spend) filter (where payment_type = '{t}') / 1000, 1) as {n}_spend_thousands, "
                            "count(*) filter (where payment_type = '{t}' and status = 'hidden') as {n}_hidden_rows")
    add(con, case, f"{drug} in Illinois by payment type: prescriptions, thousands of dollars and hidden rows", f"""
        select quarter, {split}
        from illinois_rows where drug = {quote(drug)} and file_version = 'current' group by quarter order by quarter""", ids)


def codes(con, case: Case, n: Number, back: int = 1) -> None:
    before, after = shift(n.quarter, -back), shift(n.quarter, 1)
    def cell(value: str, q: str) -> str:
        # The words matter: a hidden row exists but its values are secret; "no row" means it isn't in the file
        there, seen = f"filter (where quarter = '{q}')", f"filter (where quarter = '{q}' and status = 'reported')"
        return (f"case when count(*) {there} = 0 then 'no row' when count(*) {seen} = 0 then max(status) {there} "
                f"else ({value.format(seen=seen)})::varchar end")
    rx, dollars, price = "sum(prescriptions) {seen}", "round(sum(spend) {seen} / 1000, 1)", "round(max(price_per_unit) {seen}, 4)"
    per_rx = "round(sum(units) {seen} / nullif(sum(prescriptions) {seen}, 0), 2)"
    add(con, case, f"The rows behind {n.id} ({n.drug}, {n.quarter}), largest first: one drug code and payment type each. "
        f"before is {before}, after is {after}, spend is in thousands of dollars. rows_now above 1 means the row is repeated. "
        "states columns count the states that reported the code", f"""
        with r as (
            select *, dense_rank() over (order by top desc, drug_code, payment_type) as place
            from (select *, max(spend) filter (quarter in ('{before}', '{n.quarter}', '{after}')) over (partition by drug_code, payment_type) as top
                  from illinois_rows where drug = {quote(n.drug)} and file_version = 'current') where top is not null)
        select 'r' || place as row, drug_code, payment_type,
            {cell(rx, before)} as prescriptions_before, {cell(rx, n.quarter)} as prescriptions_now, {cell(rx, after)} as prescriptions_after,
            {cell(dollars, before)} as spend_before, {cell(dollars, n.quarter)} as spend_now, {cell(dollars, after)} as spend_after,
            {cell(price, before)} as price_before, {cell(price, n.quarter)} as price_now,
            max(national_price) filter (quarter = '{before}') as national_price_before, max(national_price) filter (quarter = '{n.quarter}') as national_price_now,
            {cell(per_rx, n.quarter)} as units_per_prescription_now,
            (select max(typical_units_per_prescription) from code_states s where s.drug_code = r.drug_code and s.quarter = '{n.quarter}') as typical_units_per_prescription,
            count(*) filter (quarter = '{n.quarter}') as rows_now,
            (select coalesce(max(states_reporting), 0) from code_states s where s.drug_code = r.drug_code and s.quarter = '{before}') as states_before,
            (select coalesce(max(states_reporting), 0) from code_states s where s.drug_code = r.drug_code and s.quarter = '{n.quarter}') as states_now
        from r where place <= 12
        group by place, drug_code, payment_type order by place""", (n.id,))


def same_type(con, case: Case, n: Number, back: int = 1, by: str = "prescriptions") -> None:
    before = shift(n.quarter, -back)
    add(con, case, f"Drugs of the same type as {n.drug} in Illinois, {before} to {n.quarter}, largest moves first", f"""
        select a.drug, b.prescriptions as prescriptions_before, a.prescriptions as prescriptions_now,
            a.prescriptions - b.prescriptions as change, round((a.spend - b.spend) / 1000, 1) as spend_change_thousands,
            (select string_agg(distinct l.status, ', ' order by l.status) from drug_list l where l.drug = a.drug
                and l.is_current) as drug_list_status
        from drug_quarters a join drug_quarters b on b.state = a.state and b.drug = a.drug and b.quarter = '{before}'
        where a.state = '{STATE}' and a.quarter = '{n.quarter}' and a.drug <> {quote(n.drug)} and a.drug <> 'All other drugs'
            and a.drug_type = (select drug_type from drug_quarters where drug = {quote(n.drug)} limit 1)
            and a.drug_type not like 'Not on%' and a.prescriptions <> b.prescriptions
        order by abs(a.{by} - b.{by}) desc, a.drug limit 8""", (n.id,))


def mirrored(con, case: Case, n: Number) -> None:
    before = shift(n.quarter, -1)
    add(con, case, f"Drugs of any type whose spending moved by about the opposite amount of {n.drug} in {n.quarter}. "
        "A near-perfect match can mean one drug was filed under another. Only matches within 25% are listed", f"""
        with moves as (
            -- No row means the drug wasn't there: zero. A row with a blank value is hidden or held: unknown
            select a.drug, a.spend - case when b.drug is null then 0 else b.spend end as change,
                a.prescriptions - case when b.drug is null then 0 else b.prescriptions end as rx
            from drug_quarters a left join drug_quarters b on b.state = a.state and b.drug = a.drug and b.quarter = '{before}'
            where a.state = '{STATE}' and a.quarter = '{n.quarter}' and a.drug <> 'All other drugs')
        select m.drug, round(m.change / 1000, 1) as spend_change_thousands, round(t.change / 1000, 1) as this_drug_thousands,
            m.rx as prescriptions_change, t.rx as this_drug_prescriptions
        from moves m, moves t where t.drug = {quote(n.drug)} and m.drug <> t.drug and m.change * t.change < 0
            and abs(m.change + t.change) <= 0.25 * abs(t.change)
        order by abs(m.change + t.change), m.drug limit 3""", (n.id,))


def states(con, case: Case, n: Number) -> None:
    add(con, case, f"{n.drug} in the other states around {n.quarter}: how many reported it, and how many saw a sharp move. "
        "first_reported is when any state first had a row for it; the files start in 2024-Q1", f"""
        select quarter, count(*) filter (prescriptions > 0) as states_reporting,
            count(*) filter (spend_change_pct < -30) as states_down_over_30_pct, count(*) filter (spend_change_pct > 30) as states_up_over_30_pct,
            round(median(prescriptions_change_pct), 1) as middle_prescriptions_change_pct,
            count(*) filter (price_change_pct < -15) as states_price_down_over_15_pct, count(*) filter (price_change_pct > 15) as states_price_up_over_15_pct,
            round(median(cost_per_prescription), 2) as middle_cost_per_prescription, max(first_reported) as first_reported
        from drug_quarters where drug = {quote(n.drug)} and state <> '{STATE}'
            and quarter between '{shift(n.quarter, -2)}' and '{shift(n.quarter, 1)}' group by quarter order by quarter""", (n.id,))


def totals(con, case: Case, first: str, last: str, ids: tuple[str, ...]) -> None:
    split = by_payment_type("max(prescriptions) filter (where payment_type = '{t}') as {n}_prescriptions, "
                            "max(change) filter (where payment_type = '{t}') as {n}_change_pct, "
                            "max(row_change) filter (where payment_type = '{t}') as {n}_rows_change_pct")
    add(con, case, "All drugs in Illinois: does the whole state look complete?", f"""
        with t as (
            select quarter, payment_type, prescriptions, row_count, hidden_rows,
                round(100 * (prescriptions / lag(prescriptions) over w - 1), 1) as change, round(100 * (row_count / lag(row_count) over w - 1), 1) as row_change
            from state_totals where state = '{STATE}' window w as (partition by payment_type order by quarter))
        select quarter, {split}
        from t where quarter between '{first}' and '{last}' group by quarter order by quarter""", ids)


def versions(con, case: Case, drug: str, ids: tuple[str, ...]) -> None:
    if con.cursor().execute("select 1 from illinois_rows where drug = ? and file_version = 'previous' limit 1", [drug]).fetchone():
        add(con, case, f"{drug}: the current file against the version before it", f"""
            with v as (select quarter, file_version, sum(spend) as spend, sum(prescriptions) as rx from illinois_rows
                       where drug = {quote(drug)} group by all)
            select n.quarter, round(p.spend / 1000, 1) as spend_previous_version_thousands, round(n.spend / 1000, 1) as spend_current_version_thousands,
                p.rx as prescriptions_previous_version, n.rx as prescriptions_current_version
            from v n join v p on p.quarter = n.quarter and p.file_version = 'previous' and n.file_version = 'current' order by n.quarter""", ids)


def drug_list(con, case: Case, drug: str, ids: tuple[str, ...]) -> None:
    add(con, case, f"{drug} on Illinois's Preferred Drug List. What was on the first saved list may have started long before it", f"""
        select 'd' || row_number() over (order by first_listed, form, status) as row, form, status, note,
            case when since_first_saved_list then 'already on the first saved list, ' else '' end || first_listed as first_listed, last_listed
        from drug_list where drug = {quote(drug)} order by drug_list.first_listed, form, status""", ids, limit=8)


def checks(con, case: Case) -> None:
    where = " or ".join(f"(quarter = '{q}'" + (f" and drug = {quote(n.drug)})" if n.drug else ")")
                        for n in case.numbers for q in ([shift(n.quarter, -1), n.quarter, shift(n.quarter, 1)] if n.drug else []))
    if where:
        add(con, case, "Why SQL checks flagged this drug, in this quarter and the ones beside it", f"""
            select 'c' || row_number() over (order by drug, quarter, check_name) as row, drug, quarter, check_name, reason
            from checks where {where} order by drug, quarter, check_name""", tuple(n.id for n in case.numbers), limit=60)


def notices(con, case: Case) -> None:
    for n in case.numbers:
        if n.drug:
            add(con, case, f"Official notices that name {n.drug}, from the two quarters before {n.quarter} to its end", f"""
                select doc_id, published, title from notice_links join notices using (doc_id)
                where drug = {quote(n.drug)} and quarter = '{n.quarter}' order by rank limit 5""", (n.id,))
    for q in sorted({n.quarter for n in case.numbers}):
        add(con, case, f"Official notices around {q} about billing or approval for all drugs", f"""
            select doc_id, published, title from notice_links join notices using (doc_id)
            where drug is null and quarter = '{q}' order by rank limit 8""")


def whole_state(con, case: Case, n: Number) -> None:
    before, ids = shift(n.quarter, -1), (n.id,)
    add(con, case, f"All drugs in every state: the largest falls in prescriptions from {before} to {n.quarter}, then Illinois", f"""
        with t as (select state, quarter, sum(prescriptions) as rx from state_totals group by all),
        c as (select a.state, round(100 * (a.rx / b.rx - 1), 1) as change from t a join t b on b.state = a.state and b.quarter = '{before}'
              where a.quarter = '{n.quarter}')
        (select state, change as prescriptions_change_pct from c where state <> '{STATE}' order by change, state limit 6)
        union all select state, change from c where state = '{STATE}'""", ids)
    add(con, case, f"How widely Illinois's drugs moved from {before} to {n.quarter}", f"""
        select 'illinois' as state, count(*) as drugs, count(*) filter (prescriptions_change_pct < -15) as drugs_down_over_15_pct,
            count(*) filter (prescriptions_change_pct > 15) as drugs_up_over_15_pct, round(median(prescriptions_change_pct), 1) as middle_drug_change_pct,
            round(median(price_change_pct), 1) as middle_price_change_pct
        from drug_quarters where state = '{STATE}' and quarter = '{n.quarter}' and spend > 0""", ids)
    add(con, case, f"The types of drug that moved most from {before} to {n.quarter}", f"""
        select a.drug_type, sum(b.prescriptions) as prescriptions_before, sum(a.prescriptions) as prescriptions_now,
            round(100 * (sum(a.prescriptions) / nullif(sum(b.prescriptions), 0) - 1), 1) as change_pct
        from drug_quarters a join drug_quarters b on b.state = a.state and b.drug = a.drug and b.quarter = '{before}'
        where a.state = '{STATE}' and a.quarter = '{n.quarter}' group by a.drug_type
        order by abs(sum(a.prescriptions) - sum(b.prescriptions)) desc, a.drug_type limit 10""", ids)
    add(con, case, "People on Illinois Medicaid", f"""
        select quarter, max(enrollment)::bigint as enrollment from drug_quarters where state = '{STATE}'
            and quarter between '{shift(n.quarter, -3)}' and '{shift(n.quarter, 1)}' group by quarter order by quarter""", ids)


def build(con, case_id: str, numbers: list[dict], with_notices: bool = True) -> Case:
    case = Case(case_id, [Number(f"n{i}", n["drug"], n["quarter"]) for i, n in enumerate(numbers, 1)])
    everyone = tuple(n.id for n in case.numbers)
    for drug in dict.fromkeys(n.drug for n in case.numbers if n.drug):
        ids = tuple(n.id for n in case.numbers if n.drug == drug)
        history(con, case, drug, ids)
        versions(con, case, drug, ids)
        drug_list(con, case, drug, ids)
    for n in case.numbers:
        if n.drug:
            codes(con, case, n)
            same_type(con, case, n)
            mirrored(con, case, n)
            states(con, case, n)
        else:
            whole_state(con, case, n)
    checks(con, case)
    quarters = sorted(n.quarter for n in case.numbers)
    totals(con, case, shift(quarters[0], -3), shift(quarters[-1], 2), everyone)
    if with_notices:
        notices(con, case)
    return case


def clearer(column: str) -> str:
    """The insight agent took states_up_over_30_pct for prescriptions. It counts states by their spending."""
    return re.sub(r"^states_(down|up)_over", r"states_spend_\1_over", column)


def until(table: Table, quarter: str) -> Table:
    """The same table without anything from after this quarter, which the report isn't about."""
    if table.columns[0] == "quarter":
        table.rows = [r for r in table.rows if r[0] <= quarter]
    table.columns = [clearer(c) for c in table.columns]
    table.title = re.sub(r", after is \d{4}-Q\d", "", table.title)
    keep = [i for i, c in enumerate(table.columns) if not c.endswith("_after")]
    table.columns, table.rows = [table.columns[i] for i in keep], [tuple(r[i] for i in keep) for r in table.rows]
    return table


def background(con, drug: str, quarter: str, brief: bool = False) -> list[Table]:
    """For the insight agent: the same tables about a drug that moved over a year, without a question to answer.

    brief is for a drug that only matters because patients moved to or from it."""
    n = Number(drug, drug, quarter)
    case = Case("", [n])
    history(con, case, drug, ())
    if not brief:
        drug_list(con, case, drug, ())
        codes(con, case, n, back=4)
        same_type(con, case, n, back=4, by="spend")  # a cheap drug's many prescriptions say little about spending
        same = next(reversed(case.tables.values()))
        same.span, same.title = "year", same.title + ". Only drugs with figures in both quarters are listed, so one that is missing may still have grown"
        states(con, case, n)
        # notice_links covers flagged numbers only, and this one may never have been flagged
        add(con, case, f"Official notices that name {drug}, from {shift(quarter, -5)} to {quarter}", f"""
            select doc_id, published, title from notices where contains(lower(title || ' ' || text), {quote(drug.lower())})
                and year(published) || '-Q' || quarter(published) between '{shift(quarter, -5)}' and '{quarter}' order by published desc limit 5""")
    tables = [until(t, quarter) for t in case.tables.values()]
    for t in tables:
        t.drug = drug
    return [t for t in tables if t.rows]


def text(case: Case) -> str:
    asked = "\n".join(f"- {n.id}: {n.drug or 'every drug in Illinois, as one question'}, {n.quarter}" for n in case.numbers)
    return f"Decide on these held numbers:\n{asked}\n\n" + "\n\n".join(t.text() for t in case.tables.values())
