"""What the audit agent passes to the insight agent: python -m agent.handoff. Plain code, no model, free.

- Numbers released after a review: the cause, the figures behind it and any notice.
- Numbers still held: the drug, the quarter and why. Never a value.
- The largest changes over a year: the same evidence tables the audit agent uses.

Every figure is one cell of a numbered table, so the insight agent can point to it and code can fill it in.
Only facts code can look up are passed. The first agent's own sentences stay in the error report, because they
may quote held figures. Every figure is looked up again in data where held numbers are blank; one that
no longer matches is left out.
"""
import argparse
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

import duckdb

from pipeline.config import FOCUS_STATE, ROOT

from . import settings
from .causes import ALL_CAUSES
from .checks import dates, same
from .data import BadQuery, open_data, query
from .packet import Table, background, clearer, shift
from .run import top_changes, whole_quarters

# Checks about how much was spent. A cause found for another check, such as units per prescription, doesn't explain a change in spending.
SPENDING = {"spend_change", "missing_row", "spend_from_nothing", "price_change"}
WHY_HELD = {
    "not reviewed": "flagged by the checks and not reviewed yet",
    "needs a person": "waiting for a person to review",
    "next quarter shows it was wrong": "the quarter after it shows that it was wrong",
}


class NotReady(Exception):
    """The insight agent must not start. The message says why."""


def rows(con, sql: str, *given) -> list[dict]:
    cur = con.execute(sql, list(given))
    names = [c[0] for c in cur.description]
    return [{k: float(v) if isinstance(v, Decimal) else v for k, v in zip(names, r)} for r in cur.fetchall()]


def error(x: dict) -> str:
    return f"{'data error' if x['decided_by'] == 'person' and not x['model'] else 'likely data error'}: {ALL_CAUSES[x['cause']]}"


def certainty(d: dict) -> str:
    """A person's decision names somebody in model only if they made it for the owner; then it says no more than the evidence does."""
    if d["decided_by"] == "person" and not d["model"]:
        return "a person approved it"
    return "backed by an official source" if d["official"] else "likely"


# Who made the decision that counts for a number, if it names somebody
DECIDED = "(select arg_max_null(d.model, d.decided_at) from ops.decisions d where (d.state, d.quarter, d.fingerprint, d.decided_by) = (s.state, s.quarter, s.fingerprint, s.decided_by) and d.drug is not distinct from s.drug)"


def ready(con) -> str:
    """The quarter to write about. It must have been audited since the data last changed, and be mostly approved."""
    last = rows(con, "select status, finished_at from ops.runs order by started_at desc limit 1")
    if not last or last[0]["status"] != "complete":
        raise NotReady("the last pipeline run didn't finish")
    audits = rows(con, "select quarter, status, started_at from ops.audits order by started_at desc")
    fresh = [a for a in audits if a["started_at"] > last[0]["finished_at"]]
    if not fresh or fresh[0]["status"] != "complete":
        raise NotReady("the audit agent hasn't finished a review since the last pipeline run")
    shares = {}
    for quarter in sorted({a["quarter"] for a in fresh if a["status"] == "complete"}, reverse=True):
        shares[quarter] = con.execute("select approved_share from dashboard_summary where level = 'state' and quarter = ?", [quarter]).fetchone()[0] or 0
        if shares[quarter] >= settings.MIN_APPROVED:
            return quarter
    raise NotReady(f"not enough is approved, and it takes {settings.MIN_APPROVED:.0%} of the quarter's spend: "
                   + ", ".join(f"{q} {s:.1%}" for q, s in shares.items()))


def reason(con, masked, d: dict, quarter: str) -> dict:
    """One released number: its cause, and the figures that still match when held numbers are blank.

    Figures from after the report's quarter are dropped: the report isn't about them."""
    later = lambda e: e["column"].endswith("_after") or bool(re.fullmatch(r"\d{4}-Q\d", e["row"])) and e["row"] > quarter
    figures, cited = [], [e for e in json.loads(d["evidence"]) if not later(e)]
    for e in cited:
        try:
            if any(same(r[0], e["value"]) for r in query(masked, e["sql"])[1]):
                figures.append({k: e[k] for k in ("table", "row", "column", "value")})
        except BadQuery:
            pass
    # Only notices that name the drug and date from the right months; the agent may have cited others
    quotes = {n["doc_id"]: n["quote"] for n in json.loads(d["notices"])}
    notices = [n | {"quote": quotes[n["doc_id"]]} for n in rows(con, """select doc_id, title, published::varchar as published, url
        from docs.documents join docs.flag_documents f using (doc_id) where f.state = ? and f.drug = ? and f.quarter = ?
            and list_contains(?::varchar[], doc_id) order by published""", FOCUS_STATE, d["drug"], d["quarter"], list(quotes))] if quotes else []
    listed = rows(con, """select form, status, note, first_listed::varchar as since, url from drug_status
        where drug = ? and not since_first_saved_list and first_listed between ? and ? order by first_listed, form""",
        d["drug"], *dates(shift(d["quarter"], -1), d["quarter"])) if d["official"] else []
    return {"drug": d["drug"], "quarter": d["quarter"], "checks": d["checks"], "explains_spending": bool(SPENDING & set(d["checks"])),
            "cause": d["cause"], "meaning": ALL_CAUSES[d["cause"]], "other_drug": d["other_drug"] if d["cause"] == "switched_drug" else None,
            "certainty": certainty(d),
            "figures": figures, "figures_left_out": len(cited) - len(figures), "notices": notices, "drug_list": listed}


def accounted_for(con, moved: list[dict], reasons: list[dict], first: str) -> set[str]:
    """Drugs whose reviewed causes account for at least half of the year's change, in the same direction."""
    out = set()
    for m in moved:
        quarters = [r["quarter"] for r in reasons if r["drug"] == m["drug"] and r["explains_spending"] and r["quarter"] > first]
        found, = con.execute("""select sum(n.spend - b.spend) from number_status n
            join number_status b on b.state = n.state and b.drug = n.drug and b.quarter_start = n.quarter_start - interval 3 month
            where n.state = ? and n.drug = ? and list_contains(?::varchar[], n.quarter) and n.status = 'approved' and b.status = 'approved'""",
            [FOCUS_STATE, m["drug"], quarters]).fetchone()
        if float(found or 0) / m["change_from_last_year"] >= 0.5:
            out.add(m["drug"])
    return out


def over_a_year(con, quarter: str, drugs: list[str]) -> dict[str, dict]:
    """How prescriptions and price moved in a year, in Illinois and the typical state, and how many other states saw a sharp move. The metrics have these from
    quarter to quarter only. The price is compared product by product, the same way as there.

    drugs: only ones that are approved in both quarters, because this reads the data with nothing blanked."""
    return {r["drug"]: r for r in rows(con, """
        with codes as (
            select n.state, d.drug, n.ndc, year(n.quarter_start) || '-Q' || quarter(n.quarter_start) as quarter, n.units, n.prescriptions, n.spend::double as spend
            from int_ndc_quarter n join int_drugs d using (ndc) where n.version_recency = 1 and n.state <> 'XX' and list_contains(?::varchar[], d.drug)),
        now as (select * from codes where quarter = ?), before as (select * from codes where quarter = ?),
        price as (
            select a.state, a.drug, 100 * (sum(a.spend / a.units * (a.units + b.units)) / sum(b.spend / b.units * (a.units + b.units)) - 1) as price
            from now a join before b using (state, ndc) where a.units > 0 and b.units > 0 and b.spend > 0 group by all),
        spent as (  -- a state with no row left stopped paying for the drug. One whose rows are all hidden is unknown
            select state, drug, case when a.drug is null then -100 else 100 * (a.s / nullif(b.s, 0) - 1) end as spent
            from (select state, drug, sum(spend) as s from before group by all having sum(spend) > 0) b left join (select state, drug, sum(spend) as s from now group by all) a using (state, drug)),
        sharp as (
            select drug, count(*) filter (state <> ? and spent < -30) as spend_down, count(*) filter (state <> ? and spent > 30) as spend_up from spent group by drug),
        used as (
            select state, drug, 100 * (a.n / nullif(b.n, 0) - 1) as used
            from (select state, drug, sum(prescriptions) as n from now group by all) a join (select state, drug, sum(prescriptions) as n from before group by all) b using (state, drug))
        select drug, max(used) filter (state = ?) as used, max(price) filter (state = ?) as price,
            median(used) filter (state <> ?) as typical_used, median(price) filter (state <> ?) as typical_price,
            case when count(price) > 0 then count(*) filter (state <> ? and price < -15) end as price_down,
            case when count(price) > 0 then count(*) filter (state <> ? and price > 15) end as price_up, any_value(spend_down) as spend_down, any_value(spend_up) as spend_up
        from sharp left join used using (drug) left join price using (state, drug) group by drug""", drugs, quarter, shift(quarter, -4), *[FOCUS_STATE] * 8)}


def every_quarter(con, quarter: str, drugs: list[str]) -> list[dict]:
    """Prescriptions and price in each quarter up to this one, with the quarter a year before it set to 100. For the chart beside a story.

    The price formula is the one in over_a_year, so a chart ends exactly where the story's figures do. A held Illinois quarter has no value.
    drugs: only ones that are approved in both quarters, as there."""
    return rows(con, """
        with codes as (
            select n.state, d.drug, n.ndc, year(n.quarter_start) || '-Q' || quarter(n.quarter_start) as quarter, n.units, n.prescriptions, n.spend::double as spend
            from int_ndc_quarter n join int_drugs d using (ndc) where n.version_recency = 1 and n.state <> 'XX' and list_contains($1::varchar[], d.drug)),
        base as (select * from codes where quarter = $3),
        price as (
            select a.state, a.drug, a.quarter, 100 * sum(a.spend / a.units * (a.units + b.units)) / sum(b.spend / b.units * (a.units + b.units)) as price
            from codes a join base b using (state, ndc) where a.units > 0 and b.units > 0 and b.spend > 0 group by all),
        used as (
            select a.state, a.drug, a.quarter, a.n, 100 * a.n / nullif(b.n, 0) as used
            from (select state, drug, quarter, sum(prescriptions) as n from codes group by all) a join (select state, drug, sum(prescriptions) as n from base group by all) b using (state, drug)),
        moved as (select state, drug, quarter, n, used, price from used left join price using (state, drug, quarter)),
        shown as (select distinct drug, q.quarter from moved, (select distinct quarter from codes where quarter <= $2) q),
        typical as (select drug, quarter, median(used) as typical_used, median(price) as typical_price from moved where state <> $4 group by all)
        select s.drug, s.quarter, coalesce(h.status = 'held', false) as is_held,
            case when is_held then null else b.n end as prescriptions, case when is_held then null else b.used end as used, case when is_held then null else b.price end as price,
            t.typical_used, t.typical_price
        from shown s left join moved b on b.state = $4 and b.drug = s.drug and b.quarter = s.quarter left join typical t on t.drug = s.drug and t.quarter = s.quarter
        left join number_status h on h.state = $4 and h.drug = s.drug and h.quarter = s.quarter order by s.drug, s.quarter""", drugs, quarter, shift(quarter, -4), FOCUS_STATE)


def cell(v, places: int = 1):
    return None if v is None else round(float(v), places)


def overview(con, quarter: str, total: dict, moved: list[dict], reasons: list[dict], explained: set[str]) -> list[Table]:
    """The tables about the whole state, before the ones about single drugs."""
    settled = lambda p: total[f"last_{p}_direction_is_clear"]
    changes = Table("", f"All drugs in Illinois, {quarter}, counting only drugs approved in both quarters. A change that says not settled could "
                    "still turn around once the held numbers are reviewed, so don't say whether it rose or fell",
                    "", ["against", "spend_change_millions", "spend_change_pct", "typical_spend_change_pct"],
                    [(f"last {p}", *((cell(total[f"change_from_last_{p}"] / 1e6), cell(100 * total[f"change_from_last_{p}_pct"])) if settled(p) else ("not settled",) * 2),
                      cell(100 * total[f"typical_change_from_last_{p}_pct"])) for p in ("quarter", "year") if total[f"change_from_last_{p}"] is not None])
    cause = lambda d: ", ".join(r["id"] for r in reasons if r["drug"] == d and r["explains_spending"]) if d in explained else "not reviewed"
    pct = lambda v: None if v is None else cell(100 * v)
    year = over_a_year(con, quarter, [m["drug"] for m in moved])
    yearly = lambda d, k: cell(year.get(d, {}).get(k))
    largest = Table("", f"The largest approved changes over a year, {quarter} against {shift(quarter, -4)}. Every change in this table is from a year before, and so are the counts of other states. "
                    "price_change compares the same products. reviewed_cause points to the causes below",
                    "", ["drug", "spend_millions", "spend_change_millions", "spend_change_pct", "prescriptions_change_pct", "price_change_pct",
                         "typical_spend_change_pct", "typical_prescriptions_change_pct", "typical_price_change_pct",
                         "states_spend_down_over_30_pct", "states_spend_up_over_30_pct", "states_price_down_over_15_pct", "states_price_up_over_15_pct", "reviewed_cause"],
                    [(m["drug"], cell(m["spend"] / 1e6), cell(m["change_from_last_year"] / 1e6), pct(m["change_from_last_year_pct"]), yearly(m["drug"], "used"), yearly(m["drug"], "price"),
                      pct(m["typical_change_from_last_year_pct"]), yearly(m["drug"], "typical_used"), yearly(m["drug"], "typical_price"),
                      *(year.get(m["drug"], {}).get(k) for k in ("spend_down", "spend_up", "price_down", "price_up")), cause(m["drug"])) for m in moved], span="year")
    types = Table("", "The types of drug whose spending moved most over a year, where held numbers can't turn the change around. Only approved spending is counted",
                  "", ["drug_type", "spend_millions", "spend_change_millions", "spend_change_pct", "typical_spend_change_pct"],
                  [(x["name"], cell(x["spend"] / 1e6), cell(x["change_from_last_year"] / 1e6), pct(x["change_from_last_year_pct"]), pct(x["typical_change_from_last_year_pct"]))
                   for x in rows(con, """select name, approved_spend as spend, change_from_last_year, change_from_last_year_pct, typical_change_from_last_year_pct from dashboard_summary
                       where level = 'type' and quarter = ? and last_year_direction_is_clear and change_from_last_year <> 0 and name not in ('All other drugs')
                       order by abs(change_from_last_year) desc, name limit 8""", quarter)], span="year")
    figures = Table("", "Figures behind the reviewed causes. at is the row they come from: a quarter, a product (r1) or another drug", "",
                    ["figure", "cause", "drug", "quarter", "measure", "at", "value"],
                    [(f"{r['id']}.{i}", r["id"], r["drug"], r["quarter"], clearer(f["column"]), f["row"], f["value"] or None) for r in reasons for i, f in enumerate(r["figures"], 1)])
    return [t for t in (changes, largest, types, figures) if t.rows]


def build(db: Path, quarter: str | None = None) -> dict:
    """What to pass on. With a quarter, for checking stories already written: it doesn't ask whether the agent may start."""
    with duckdb.connect(str(db), read_only=True) as con:
        quarter = quarter or ready(con)
        first, top = shift(quarter, -4), top_changes(con, quarter)
        masked = open_data(db, approved_only=True)
        in_scope = "s.state = ? and (s.quarter = ? or (list_contains(?::varchar[], s.drug) and s.quarter between ? and ?))"
        scope = [FOCUS_STATE, quarter, top, first, quarter]
        released = rows(con, f"""
            select s.drug, s.quarter, s.cause, s.other_drug, d.decided_by, d.model, d.official, d.evidence, d.notices,
                (select list(check_name order by check_name) from flags f where f.state = s.state and f.drug = s.drug and f.quarter = s.quarter) as checks
            from number_status s join ops.decisions d using (state, drug, quarter, fingerprint)
            where s.status = 'approved' and s.flags > 0 and d.verdict = 'approve' and d.decided_by = s.decided_by and {in_scope}
            qualify row_number() over (partition by s.drug, s.quarter order by d.decided_at desc) = 1
            order by s.quarter desc, s.spend desc, s.drug""", *scope)
        reasons = [{"id": f"c{i}"} | reason(con, masked, d, quarter) for i, d in enumerate(released, 1)]
        # Patients who left one drug went to another, so what is held about that one matters too
        partners = sorted({r["other_drug"] for r in reasons if r["other_drug"]} - set(top))
        scope[2] = top + partners
        held = [{"drug": h["drug"], "quarter": h["quarter"],
                 "why": WHY_HELD.get(h["held_because"]) or error(h)}
                for h in rows(con, f"""select s.drug, s.quarter, s.held_because, s.cause, s.decided_by, {DECIDED} as model from number_status s
                    where s.status = 'held' and {in_scope} order by s.quarter desc, s.drug""", *scope)]
        for q, x in whole_quarters(con, quarter).items():
            why = error(x) if x["verdict"] == "data error" else WHY_HELD["needs a person" if x["verdict"] else "not reviewed"]
            held.insert(0, {"drug": None, "quarter": q, "why": why})
        change = """name as drug, spend, approved_share, change_from_last_quarter, change_from_last_quarter_pct, last_quarter_direction_is_clear,
            change_from_last_year, change_from_last_year_pct, last_year_direction_is_clear, typical_change_from_last_year_pct, typical_change_from_last_quarter_pct"""
        total, = rows(con, f"select {change} from dashboard_summary where level = 'state' and quarter = ?", quarter)
        moved = rows(con, f"""select {change} from dashboard_summary where level = 'drug' and quarter = ? and list_contains(?::varchar[], name)
            and change_from_last_year <> 0 order by abs(change_from_last_year) desc""", quarter, top)
        explained = accounted_for(con, moved, reasons, first)
        tables = overview(con, quarter, total, moved, reasons, explained)
        for drug, brief in [(m["drug"], False) for m in moved] + [(d, True) for d in partners]:
            tables += background(masked, drug, quarter, brief)
        for i, t in enumerate(tables, 1):
            t.id = f"T{i}"
    return {"state": FOCUS_STATE, "quarter": quarter, "total": total, "changes": moved, "reasons": reasons, "held": held,
            "explained": sorted(explained), "tables": {t.id: t for t in tables}}


def text(h: dict) -> str:
    """The same content as the insight agent reads it."""
    tables = list(h["tables"].values())
    general, single = [t for t in tables if t.drug is None], [t for t in tables if t.drug is not None]
    out = [f"# Illinois Medicaid drug spending, {h['quarter']}", f"{h['total']['approved_share']:.1%} of the quarter's spending is approved.",
           *(f"\n{t.text()}" for t in general),
           "", "# Reviewed causes", "Each one is about its own quarter against the quarter before. Never make one sound more certain than it is here."]
    for r in h["reasons"]:
        out += [f"- {r['id']}: {r['drug']}, {r['quarter']} (flagged by {', '.join(r['checks'])}): {r['meaning']}" + (f"; other drug: {r['other_drug']}" if r["other_drug"] else "")
                + f". Certainty: {r['certainty']}" + ("" if r["explains_spending"] else ". It doesn't explain a change in spending"),
                *([] if not r["figures_left_out"] else [f"  - {'Its figures' if not r['figures'] else 'Some of its figures'} rest on numbers that are held, so they aren't shown"]),
                *(f"  - {t.drug}'s own quarters are in {t.id}. Use them to show where the patients went" for t in single
                  if t.drug == r["other_drug"] and t.columns[0] == "quarter" and "spend_millions" in t.columns),
                *([] if r["figures"] or r["figures_left_out"] else ["  - No figures were recorded with it"]),
                *(f"  - Drug list: {x['form']} {x['status']} since {x['since']}" + (f" ({x['note']})" if x["note"] else "") for x in r["drug_list"]),
                *(f"  - Notice {n['doc_id']}, {n['published']}, {n['title']}: \"{n['quote']}\"" for n in r["notices"])]
    waiting = {}
    for x in h["held"]:
        waiting.setdefault((x["quarter"], x["why"]), []).append(x["drug"] or "every drug")
    out += ["", "# Held back", "Don't guess their values or build a story on them. A blank figure, or the word held, is a number under review, not a zero.",
            *(f"- {q}, {why}: {', '.join(drugs)}" for (q, why), drugs in waiting.items())]
    if single:
        out += ["", "# Background on the drugs that moved most", "Unless a reviewed cause covers the change, no one has reviewed why it happened, and any cause you find is only a possible explanation.",
                *(f"\n{t.text()}" for t in single)]
    return "\n".join(out)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", type=Path, default=ROOT / "data")
    a = p.parse_args()
    try:
        print(text(build(a.data_dir / "audit.duckdb")))
    except NotReady as e:
        print(f"NOT READY: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
