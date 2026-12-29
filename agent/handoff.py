"""What the audit agent passes to the insight agent: python -m agent.handoff. Plain code, no model, free.

- Numbers released after a review: the cause, the figures behind it and any notice.
- Numbers still held: the drug, the quarter and why. Never a value.
- Large changes that no reviewed cause accounts for: the same evidence tables the audit agent uses.

Only facts code can look up are passed. The first agent's own sentences stay in the error report, because they
may quote held figures. Every figure is looked up again in data where held numbers are blank; one that
no longer matches is left out.
"""
import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

import duckdb

from pipeline.config import FOCUS_STATE, ROOT

from . import settings
from .causes import ALL_CAUSES
from .checks import dates, same
from .data import BadQuery, open_data, query
from .packet import background, shift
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


def reason(con, masked, d: dict) -> dict:
    """One released number: its cause, and the figures that still match when held numbers are blank."""
    figures, cited = [], json.loads(d["evidence"])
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


def build(db: Path) -> dict:
    with duckdb.connect(str(db), read_only=True) as con:
        quarter = ready(con)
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
        reasons = [reason(con, masked, d) for d in released]
        held = [{"drug": h["drug"], "quarter": h["quarter"],
                 "why": WHY_HELD.get(h["held_because"]) or error(h)}
                for h in rows(con, f"""select s.drug, s.quarter, s.held_because, s.cause, s.decided_by, {DECIDED} as model from number_status s
                    where s.status = 'held' and {in_scope} order by s.quarter desc, s.drug""", *scope)]
        for q, x in whole_quarters(con, quarter).items():
            why = error(x) if x["verdict"] == "data error" else WHY_HELD["needs a person" if x["verdict"] else "not reviewed"]
            held.insert(0, {"drug": None, "quarter": q, "why": why})
        change = """name as drug, spend, approved_share, change_from_last_quarter, change_from_last_quarter_pct, last_quarter_direction_is_clear,
            change_from_last_year, change_from_last_year_pct, last_year_direction_is_clear, typical_change_from_last_year_pct"""
        total, = rows(con, f"select {change} from dashboard_summary where level = 'state' and quarter = ?", quarter)
        moved = rows(con, f"""select {change} from dashboard_summary where level = 'drug' and quarter = ? and list_contains(?::varchar[], name)
            and change_from_last_year <> 0 order by abs(change_from_last_year) desc""", quarter, top)
        explained = accounted_for(con, moved, reasons, first)
    return {"state": FOCUS_STATE, "quarter": quarter, "total": total, "changes": moved, "reasons": reasons, "held": held,
            "evidence": {m["drug"]: background(masked, m["drug"], quarter) for m in moved if m["drug"] not in explained}}


def text(h: dict) -> str:
    """The same content as the insight agent reads it."""
    money = lambda v: "unknown" if v is None else f"{'-' if v < 0 else ''}${abs(v) / 1e6:,.1f} million"
    pct = lambda v: "unknown" if v is None else f"{v:+.1%}"
    t, q = h["total"], h["quarter"]
    direction = lambda period: "" if t[f"last_{period}_direction_is_clear"] else ". Don't say it rose or fell: held numbers could turn it around"
    out = [f"# Illinois Medicaid drug spending, {q}", f"{t['approved_share']:.1%} of the quarter's spending is approved. Changes count only drugs approved in both quarters.",
           f"- Change from last quarter: {money(t['change_from_last_quarter'])} ({pct(t['change_from_last_quarter_pct'])}){direction('quarter')}",
           f"- Change from last year: {money(t['change_from_last_year'])} ({pct(t['change_from_last_year_pct'])}){direction('year')}",
           "", "# Largest approved changes over a year", "drug | spend | change | change in % | typical state's change in %",
           *(f"{m['drug']} | {money(m['spend'])} | {money(m['change_from_last_year'])} | {pct(m['change_from_last_year_pct'])} | {pct(m['typical_change_from_last_year_pct'])}" for m in h["changes"]),
           "", "# Reviewed causes", "Each one is about its own quarter against the quarter before, and only the checks named. Never make one sound more certain than it is here."]
    for r in h["reasons"]:
        out += [f"- {r['drug']}, {r['quarter']} (flagged by {', '.join(r['checks'])}): {r['meaning']}" + (f"; other drug: {r['other_drug']}" if r["other_drug"] else "") + f". Certainty: {r['certainty']}",
                *(f"  - {f['column']} = {f['value'] or 'blank'} for {f['row']} ({f['table'].split('. ')[0]})" for f in r["figures"]),
                *([] if r["figures"] else ["  - Its figures rest on numbers that are held, so they aren't shown" if r["figures_left_out"] else "  - No figures were recorded with it"]),
                *(f"  - Drug list: {x['form']} {x['status']} since {x['since']}" + (f" ({x['note']})" if x["note"] else "") + f" {x['url']}" for x in r["drug_list"]),
                *(f"  - Notice {n['doc_id']}, {n['published']}, {n['title']}: \"{n['quote']}\" {n['url']}" for n in r["notices"])]
    out += ["", "# Held back", "Don't guess their values or build a story on them. You may say that they are under review.",
            *(f"- {x['drug'] or 'Every drug'}, {x['quarter']}: {x['why']}" for x in h["held"])]
    if h["evidence"]:
        out += ["", "# Background for large changes that no reviewed cause accounts for",
                "No one has reviewed why these moved over the year. Call any cause you find here a possible explanation. A blank figure, or the word held, is a number under review, not a zero."]
        out += [f"\n# {drug}\n{tables}" for drug, tables in h["evidence"].items()]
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
