"""Code checks on what the agent says. The agent never has the last word.

First, every figure it cites is looked up again. Then an approval must fit its own cause: the definition of
each cause says what the data has to show. These checks can only stop an approval, never make one.
"""
from .causes import CAUSES
from .data import STATE, BadQuery, query
from .packet import Case, Number, Table, quote, shift
from .settings import HUMAN_OVER

MIN_STATES = 5  # other states that must confirm that a new drug is real

# The SQL checks each cause can explain. A number held for anything else as well goes to a person: more patients, for
# example, don't explain more units for each of them. Nothing explains hidden values, because nobody can see them.
EXPLAINS = {
    "price_change": {"spend_change", "price_change"},
    "switched_drug": {"spend_change", "spend_from_nothing", "missing_row"},
    "coverage_change": {"spend_change", "spend_from_nothing", "missing_row"},
    "left_market": {"spend_change", "missing_row"},
    "use_change": {"spend_change"},
    "earlier_quarter_wrong": {"spend_change", "spend_from_nothing", "missing_row", "price_change"},
    "new_drug": {"spend_change", "spend_from_nothing"},
}


def as_number(text) -> float | None:
    try:
        return float(str(text).replace(",", "").replace("$", "").replace("%", "").strip())
    except ValueError:
        return None


def same(found, quoted) -> bool:
    if found is None:  # shown to the agent as an empty cell
        return str(quoted).strip().lower() in ("", "blank", "empty", "none", "null")
    a, b = as_number(found), as_number(quoted)
    if a is None or b is None:
        return str(found).strip().lower() == str(quoted).strip().lower()
    return abs(a - b) <= 0.01 * max(abs(a), 0.01)


def cell_sql(table: Table, row: str, column: str) -> str:
    name = lambda c: '"' + c.replace('"', '""') + '"'
    # On its own lines: the agent's query may end in a comment
    return f"select {name(column)} from (\n{table.sql}\n) where {name(table.columns[0])}::varchar = {quote(row)}"


def evidence_problems(con, case: Case, finding: dict) -> list[str]:
    """What is wrong with the cited figures, in words the model can act on. Adds the query to each good one."""
    problems, about_it = [], False
    for e in finding["evidence"]:
        where = f"{e['table']}, row {e['row']}, column {e['column']}"
        table = case.tables.get(e["table"])
        if table is None:
            problems.append(f"{where}: there is no table {e['table']}")
        elif e["column"] not in table.columns:
            problems.append(f"{where}: no such column")
        else:
            sql = cell_sql(table, e["row"], e["column"])
            try:
                found = [r[0] for r in query(con, sql)[1]]
            except BadQuery:
                found = []
            if not found:
                problems.append(f"{where}: no such row")
            elif not any(same(v, e["value"]) for v in found):
                problems.append(f"{where}: the value is {'blank' if found[0] is None else str(found[0])[:100]}, not {e['value']}")
            else:
                e["sql"] = sql
                about_it |= finding["number"] in table.numbers
    if finding["verdict"] != "unclear":
        if len({(e["table"], e["row"], e["column"]) for e in finding["evidence"]}) < 2:
            problems.append("give at least two different figures")
        if not about_it:
            problems.append(f"give at least one figure from a table about {finding['number']}")
    for n in finding.get("notices", []):
        text = con.cursor().execute("select text from notices where doc_id = ?", [n["doc_id"]]).fetchone()
        flat = lambda s: " ".join(s.lower().split())
        if text is None:
            problems.append(f"there is no notice {n['doc_id']}")
        elif len(n["quote"]) < 20 or flat(n["quote"]) not in flat(text[0]):
            problems.append(f"notice {n['doc_id']}: the quote must be copied word for word, 20 characters or more")
    return problems


def form_problems(case: Case, findings: list[dict]) -> list[str]:
    asked, given = [n.id for n in case.numbers], [f["number"] for f in findings]
    problems = [] if sorted(asked) == sorted(given) else [f"give exactly one finding for each of: {', '.join(asked)}"]
    for f in findings:
        if f["cause"] not in CAUSES[f["verdict"]]:
            problems.append(f"{f['number']}: the cause {f['cause']} doesn't belong to the verdict {f['verdict']}")
    return problems


def facts(con, drug: str, quarter: str) -> dict:
    """The drug's own figures for one quarter, or an empty dict."""
    cur = con.cursor()
    cur.execute("select * from drug_quarters where state = ? and drug = ? and quarter = ?", [STATE, drug, quarter])
    row = cur.fetchone()
    return dict(zip([c[0] for c in cur.description], row)) if row else {}


def names_the_drug(con, number: Number, finding: dict) -> bool:
    """Whether it cites a notice that names the drug and dates from the right months. notice_links holds only those."""
    cited = [x["doc_id"] for x in finding.get("notices", [])]
    return bool(cited) and con.cursor().execute("select count(*) from notice_links where drug = ? and quarter = ? and list_contains(?::varchar[], doc_id)",
                                                [number.drug, number.quarter, cited]).fetchone()[0] > 0


def list_changed(con, number: Number) -> bool:
    return con.cursor().execute("select count(*) from drug_list where drug = ? and not since_first_saved_list and first_listed between ? and ?",
                                [number.drug, *dates(shift(number.quarter, -1), number.quarter)]).fetchone()[0] > 0


def official(con, number: Number, finding: dict) -> bool:
    """Whether an official source backs the cause. Notices and lists speak about coverage and products, not about prices or use."""
    return (finding["cause"] in ("coverage_change", "switched_drug", "left_market") and number.drug is not None
            and (names_the_drug(con, number, finding) or list_changed(con, number)))


def approval_problem(con, number: Number, finding: dict) -> str | None:
    """Why the agent can't approve this, or None. A reason that doesn't hold comes before the size of the number."""
    if problem := cause_problem(con, number, finding):
        return problem
    if facts(con, number.drug, number.quarter)["spend"] > HUMAN_OVER:
        return f"over ${HUMAN_OVER / 1e6:.0f} million, so a person approves it"
    return None


def cause_problem(con, number: Number, finding: dict) -> str | None:
    """Why the reason for an approval doesn't hold, or None. Each rule follows from what the cause means."""
    if number.drug is None:
        return "the agent can't release a whole quarter"
    drug, q, cause = number.drug, number.quarter, finding["cause"]
    now, before = facts(con, drug, q), facts(con, drug, shift(q, -1))
    one = lambda sql, given: con.cursor().execute(sql, given).fetchone()
    raised = {r[0] for r in con.cursor().execute("select check_name from checks where drug = ? and quarter = ?", [drug, q]).fetchall()}
    spend, spend_before = now.get("spend"), before.get("spend")

    # Whatever the cause: these mean the number itself can't be right or can't be known
    if bad := raised & {"invalid_values", "zero_spend"}:
        return f"the number includes impossible or missing values ({', '.join(sorted(bad))})"
    if spend is None:
        return "every value is hidden"
    repeated, = one("""select count(*) from (select 1 from illinois_rows where drug = ? and quarter = ?
        and file_version = 'current' group by drug_code, payment_type having count(*) > 1)""", [drug, q])
    if repeated:
        return "the same row appears twice"
    version = one("""select sum(spend) from illinois_rows where drug = ? and quarter = ? and file_version = 'previous'""", [drug, q])[0]
    if version and abs(spend / version - 1) > 0.1:
        return "CMS changed the number by over 10% in a later version"
    # Last quarter's rows that show nothing now, and whether most states still report those drug codes
    hidden, gone, only_here = one("""
        with states as (select drug_code, max(states_reporting) filter (quarter = $before) as was,
                            coalesce(max(states_reporting) filter (quarter = $now), 0) as still from code_states group by 1)
        select sum(a.spend) filter (b.status = 'hidden'), sum(a.spend) filter (b.status is null),
            sum(a.spend) filter (b.status is null and s.still > 0.5 * s.was)
        from illinois_rows a left join states s using (drug_code)
        left join illinois_rows b on b.drug_code = a.drug_code and b.payment_type = a.payment_type and b.quarter = $now and b.file_version = 'current'
        where a.drug = $drug and a.quarter = $before and a.file_version = 'current'""", {"drug": drug, "now": q, "before": shift(q, -1)})
    named = names_the_drug(con, number, finding)
    large = 0.25 * (spend_before or 0)
    if (hidden or 0) > large:
        return "rows that held over a quarter of last quarter's spending are now hidden"
    if (only_here or 0) > large and not (cause == "coverage_change" and named):
        return "rows that held over a quarter of last quarter's spending are gone, while most states still report them"
    if (gone or 0) > large and cause not in ("left_market", "coverage_change", "switched_drug"):
        return "rows that held over a quarter of last quarter's spending are gone"

    others = one("""select count(*) filter (b.prescriptions > 0), count(*) filter (b.prescriptions > 0 and a.prescriptions <= 0.2 * b.prescriptions),
            median(a.prescriptions_change_pct), median(a.price_change_pct)
        from drug_quarters a join drug_quarters b on b.state = a.state and b.drug = a.drug and b.quarter = ?
        where a.drug = ? and a.quarter = ? and a.state <> ?""", [shift(q, -1), drug, q, STATE])
    had, collapsed, typical_rx, typical_price = others
    price, rx = now.get("price_change_pct"), now.get("prescriptions_change_pct")
    shares = lambda mine, theirs, part: None not in (mine, theirs) and mine * theirs > 0 and abs(theirs) >= part * abs(mine)

    # A cause that hardly moved can't explain why the number looked odd
    moved_by = {"price_change": price, "use_change": rx, "switched_drug": rx}
    if cause in moved_by and abs(moved_by[cause] or 0) < 10:
        return f"{'the price' if cause == 'price_change' else 'use'} hardly moved, so it doesn't explain the number"

    if cause == "price_change":
        national = one("""select median(100 * (n.p / b.p - 1)) from
            (select drug_code, max(national_price) as p from illinois_rows where drug = ? and quarter = ? group by 1) n
            join (select drug_code, max(national_price) as p from illinois_rows where drug = ? and quarter = ? group by 1) b using (drug_code)""",
            [drug, q, drug, shift(q, -1)])[0]
        if not (shares(price, typical_price, 0.5) or shares(price, national, 0.5)):
            return "the price didn't move the same way in other states or in the national average"
    elif cause == "left_market":
        if not (had and collapsed > had / 2 and spend <= 0.2 * (spend_before or 0)):
            return "most other states still report the drug"
    elif cause == "coverage_change":
        if not named and not list_changed(con, number):
            return "no change on the state's drug list, and no cited notice names the drug"
    elif cause == "switched_drug":
        other = facts(con, finding["other_drug"], q)
        other_before = facts(con, finding["other_drug"], shift(q, -1))
        if not other or finding["other_drug"] == drug:
            return "it doesn't name the other drug"
        # No row means the drug wasn't sold yet: zero. A blank value is hidden: unknown
        amount = lambda f, key: f[key] if f else 0
        if None in [amount(f, key) for f in (now, before, other, other_before) for key in ("prescriptions", "spend")]:
            return f"part of {drug} or {finding['other_drug']} is hidden, so the two can't be compared"
        if other["drug_type"] != now["drug_type"] or now["drug_type"].startswith("Not on"):
            return f"the drug list doesn't show that {finding['other_drug']} treats the same thing"
        mine = now["prescriptions"] - amount(before, "prescriptions")
        theirs = other["prescriptions"] - amount(other_before, "prescriptions")
        if mine * theirs >= 0 or abs(theirs) < 0.25 * abs(mine):
            return f"{finding['other_drug']} didn't move the other way by enough"
        moved, gained = spend - amount(before, "spend"), other["spend"] - amount(other_before, "spend")
        if abs(moved + gained) <= 0.05 * abs(moved):
            return f"{finding['other_drug']} gained the same dollars, which points to a filing mistake"
    elif cause == "use_change":
        if price is not None and abs(price) > 10:
            return "the price moved too, so use alone doesn't explain it"
        year = facts(con, drug, shift(q, -4)).get("prescriptions_change_pct")
        if not (shares(rx, typical_rx, 1 / 3) or shares(rx, year, 1 / 3)):
            return "use didn't change the same way in other states or in the same quarter last year"
    elif cause == "new_drug":
        if not now["is_new"]:
            return f"a state first reported it in {now['first_reported']}, so it isn't new" if now["first_reported"] > "2024-Q1" else "it isn't new"
        # A hidden row stands for at most 10 prescriptions
        if now["prescriptions"] <= (before.get("prescriptions") or 0) + 10 * (before.get("hidden_rows") or 0):
            return "its use didn't grow"
        states, all_now, all_before, cost = one("""select count(*) filter (quarter = $now and prescriptions > 0), sum(prescriptions) filter (quarter = $now),
                coalesce(sum(prescriptions) filter (quarter = $before), 0), median(cost_per_prescription) filter (quarter = $now)
            from drug_quarters where drug = $drug and state <> $state""", {"now": q, "before": shift(q, -1), "drug": drug, "state": STATE})
        if states < MIN_STATES or all_now <= all_before:
            return "its use isn't growing in at least five other states"
        if abs(now["cost_per_prescription"] / cost - 1) > 0.25:
            return "a prescription doesn't cost about the same as in other states"
    elif cause == "earlier_quarter_wrong":
        earlier = facts(con, drug, shift(q, -2)).get("spend")
        if not (earlier and spend_before is not None and abs(spend / earlier - 1) <= 0.25
                and min(abs(spend_before / earlier - 1), abs(spend_before / spend - 1)) > 0.3):
            return "this quarter doesn't match the one before last"
    if left := raised - EXPLAINS[cause]:
        return f"the reason doesn't explain everything the checks flagged ({', '.join(sorted(left)).replace('_', ' ')})"
    return None


def dates(first: str, last: str) -> tuple[str, str]:
    """The first day of one quarter and the last day of another."""
    end = int(last[-1]) * 3
    return f"{first[:4]}-{int(first[-1]) * 3 - 2:02d}-01", f"{last[:4]}-{end:02d}-{30 if end in (6, 9) else 31}"
