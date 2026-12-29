"""Make the report page: python -m report.build [--open]. Plain code, no model, free.

It reads the results in data/audit.duckdb, puts them into one HTML file as data, and the page draws its own
charts from them. The file needs no internet and no server. The pipeline, the audit and the review command
each make a new page when they finish, so this command is only needed to make one more.

Pages go to reports/, and reports/latest.html is always the newest. Pages about another data folder, such as
the demo copy with planted errors, stay in that folder and never replace it.
"""
import argparse
import json
import re
import sys
import webbrowser
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import duckdb

from agent import handoff, insight, settings
from agent.causes import ALL_CAUSES
from agent.checks import same
from agent.data import BadQuery, open_data, query
from agent.figures import write
from agent.packet import shift
from agent.run import newest_quarter, whole_quarters
from pipeline.config import FOCUS_STATE, ROOT

HERE = Path(__file__).parent
STATE_NAME = "Illinois"
TYPES, MOVERS, IN_REVIEW, COMPARED = 10, 6, 6, 10  # rows in each chart
CHARTS = 2  # drugs charted beside one story
HIGH, MEDIUM = 0.005, 0.001  # severity: dollars in question as a share of the quarter's spending

NEXT_STEP = {
    "wrong_price": "Check this drug's payments and units in the claims, and correct the file if they're wrong.",
    "wrong_units": "Check how this drug's units are counted in the claims, and correct the file if they're wrong.",
    "missing_spending": "Find the claims reported with $0 and add what was paid.",
    "duplicate_rows": "Remove the repeated rows and report the quarter again.",
    "impossible_values": "Find the claims behind the impossible values and correct them.",
    "incomplete_state": "Ask which managed care plans or claim batches are missing, and wait for the corrected file.",
    "incomplete_drug": "Look for claims that weren't reported for this drug.",
    "wrong_drug": "Check which drug these claims belong to, and move them.",
    "wrong_revision": "Ask CMS why the number changed in the newer file.",
    "earlier_quarter_wrong": "Correct the quarter named here. The one after it looks right.",
}
CONFIRM = "The audit agent found a likely reason. Confirm it, or call it an error."
DECIDE = "Look into it, then approve it or call it an error."
UNREVIEWED = "Run the audit, so the agent can look into it."
# Until then, price changes were measured against the average of two quarters, and explanations may quote them that way
PLAIN_PRICES = datetime(2026, 12, 28, 20, tzinfo=timezone(timedelta(hours=-6)))


def rows(con, sql: str, *given) -> list[dict]:
    cur = con.execute(sql, list(given))
    names = [c[0] for c in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def plain(text: str | None) -> str | None:
    """The agent's explanation without its pointers to tables the reader can't see, such as (T4, row r1)."""
    return text and re.sub(r"\s*\((?:in |see )?(?:T|S)\d+[^)]*\)", "", text)


def name(quarter: str) -> str:
    return f"{quarter[-2:]} {quarter[:4]}"


def tidy(reason: str) -> str:
    """A check's message, with a single row in the singular."""
    return reason.replace("1 rows report ", "1 row reports ") if reason.startswith("1 rows") else re.sub(
        r"^1 large rows from last quarter are gone, worth \$(\d+) then", lambda m: f"1 large row from last quarter is gone, worth ${int(m[1]):,} then", reason)


def quotes(said: str, share) -> bool:
    """Whether a text gives this change as a percentage, such as 17% or 17.4%."""
    return share is not None and any(abs(float(n) - abs(100 * float(share))) <= (0.05 if "." in n else 0.5) for n in re.findall(r"(\d+(?:\.\d+)?) ?%", said))


def checked(data, x: dict) -> dict:
    """The cited figures that still match the data, how many don't, and the explanation unless it quotes one of those."""
    good, old = [], []
    for e in json.loads(x["evidence"] or "[]"):
        try:
            still = any(same(r[0], e["value"]) for r in query(data, e["sql"])[1])
        except BadQuery:
            still = False
        (good if still else old).append(e)
    said = plain(x["explanation"])
    for e in old:
        number = str(e["value"]).lstrip("+-$").rstrip("%")
        if said and (number in said or (re.fullmatch(r"[\d.]+", number) and f"{float(number):.0f}%" in said)):
            said = None
    if said and x["decided_at"] < PLAIN_PRICES and any(quotes(said, x.get(old_way)) and not quotes(said, x.get(plain_way))
                                                       for old_way, plain_way in (("price_shift", "price_change_pct"), ("peer_price_shift", "peer_price_change_pct"))):
        said = None
    return {"evidence": [{"shows": e["shows"], "value": e["value"], "what": e["column"].replace("_", " "), "where": e["row"]} for e in good],
            "outdated": len(old), "explanation": said, "explanation_outdated": bool(x["explanation"]) and said is None}


def finding(data, x: dict, total: float) -> dict:
    is_error = x["held_because"] in ("data error", "next quarter shows it was wrong")
    # A check can put more in question than was ever spent, when the quarter before it was the wrong one
    asked = min(float(x["dollars"] or 0), max(float(x["spend"] or 0), float(x["spend_last_quarter"] or 0)))
    if x["held_because"] == "next quarter shows it was wrong":
        cause, step = "the quarter after it shows that it was wrong", NEXT_STEP["earlier_quarter_wrong"]
    elif is_error:
        cause, step = ALL_CAUSES[x["cause"]], NEXT_STEP[x["cause"]]
    elif x["held_because"] == "not reviewed":
        cause, step = "not reviewed yet", UNREVIEWED
    elif x["agent_verdict"] == "approve":
        cause, step = f"maybe real: {ALL_CAUSES[x['agent_cause']]}", CONFIRM
    else:
        cause, step = ALL_CAUSES["no_explanation"], DECIDE
    return {
        "drug": x["drug"], "quarter": x["quarter"], "is_error": is_error, "unreviewed": x["held_because"] == "not reviewed", "cause": cause, "next_step": step,
        "spend": x["spend"], "dollars": asked, "severity": "high" if asked >= HIGH * total else "medium" if asked >= MEDIUM * total else "low",
        "flags": [tidy(f) for f in x["flags"] or []], "why_waiting": None if is_error else x["to_person"], **checked(data, x),
    }


def findings(con, data, quarter: str, total: float) -> list[dict]:
    """Everything held that matters now: this quarter's numbers, and older ones somebody has already looked into."""
    found = rows(con, """
        with decided as (
            select * from ops.decisions where state = $1 and drug is not null
            qualify row_number() over (partition by drug, quarter, fingerprint order by decided_by = 'person' desc, decided_at desc) = 1)
        select s.drug, s.quarter, s.held_because, s.cause, s.spend, m.spend_last_quarter,
            m.price_change_pct, m.price_shift, m.peer_price_change_pct, m.peer_price_shift, d.decided_at, d.agent_verdict, d.agent_cause, d.to_person, d.explanation, d.evidence,
            (select list(reason order by dollars_affected desc, check_name) from flags f where (f.state, f.drug, f.quarter) = (s.state, s.drug, s.quarter)) as flags,
            (select max(dollars_affected) from flags f where (f.state, f.drug, f.quarter) = (s.state, s.drug, s.quarter)) as dollars
        from number_status s join metrics_state_drug_quarter m using (state, drug, quarter) left join decided d using (drug, quarter, fingerprint)
        where s.state = $1 and s.status = 'held' and s.held_because <> 'whole state' and (s.quarter = $2 or s.held_because <> 'not reviewed')
        order by s.drug, s.quarter""", FOCUS_STATE, quarter)
    return sorted((finding(data, x, total) for x in found), key=lambda f: (-f["dollars"], -float(f["spend"] or 0), f["drug"], f["quarter"]))


def whole(con, data, quarter: str) -> list[dict]:
    """Later quarters in which the whole state looks wrong: one finding each, not one per drug."""
    out = []
    for q, x in whole_quarters(con, quarter).items():
        said = rows(con, """select decided_at, explanation, evidence from ops.decisions where state = ? and drug is null and quarter = ? and fingerprint = ?
            order by decided_by = 'person' desc, decided_at desc limit 1""", FOCUS_STATE, q, x["fingerprint"])
        numbers, spend = con.execute("select count(*), sum(spend) from number_status where state = ? and quarter = ? and status = 'held'", [FOCUS_STATE, q]).fetchone()
        reason, = con.execute("select reason from flags where state = ? and quarter = ? and check_name = 'state_prescriptions' limit 1", [FOCUS_STATE, q]).fetchone()
        is_error = x["verdict"] == "data error"
        out.append({"quarter": q, "numbers": numbers, "spend": spend, "reason": reason, "is_error": is_error,
                    "cause": ALL_CAUSES[x["cause"]] if is_error else "it looks incomplete, and waits for a decision" if x["verdict"] else "it looks incomplete, and hasn't been reviewed",
                    "next_step": NEXT_STEP["incomplete_state"], **(checked(data, said[0]) if said else {"evidence": [], "outdated": 0, "explanation": None, "explanation_outdated": False})})
    return out


def plain_files(text: str) -> str:
    """File names a reader knows: sdud_2026 is the 2026 spending file."""
    return re.sub(r"\b(sdud|nadac)_(\d{4})\b", lambda m: f"the {m[2]} {'spending' if m[1] == 'sdud' else 'price'} file", text)


def file_notes(con) -> list[dict]:
    """What the file checks of the last run noted. Only those about this state or a whole file can touch its numbers;
    the others can only move the typical state, a little."""
    words = {"MCOU:": "Managed care:", "FFSU:": "Paid directly by the state:"}
    return [{"about": x["state"] or plain_files(x["dataset"]).capitalize(), "quarter": x["quarter"], "ours": x["state"] in (FOCUS_STATE, "XX", None),
             "detail": re.sub(r"^(MCOU|FFSU):", lambda m: words[m[0]], x["detail"])}
            for x in rows(con, """select dataset, state, quarter, detail from ops.health_findings
                where severity = 'finding' and run_id = (select run_id from ops.runs order by started_at desc limit 1) order by state = ? desc, state, quarter, detail""", FOCUS_STATE)]


def released(con) -> list[dict]:
    """Flagged numbers that were approved, and by whom."""
    found = rows(con, """
        select s.drug, s.quarter, s.spend, s.cause, s.other_drug, s.decided_by, d.model from number_status s
        join ops.decisions d using (state, drug, quarter, fingerprint)
        where s.state = ? and s.status = 'approved' and s.flags > 0 and d.decided_by = s.decided_by
        qualify row_number() over (partition by s.drug, s.quarter order by d.decided_at desc) = 1
        order by s.quarter desc, s.spend desc, s.drug""", FOCUS_STATE)
    return [{"drug": x["drug"], "quarter": x["quarter"], "spend": x["spend"], "cause": ALL_CAUSES[x["cause"]] + (f" ({x['other_drug']})" if x["other_drug"] else ""),
             "by": "the audit agent" if x["decided_by"] == "agent" else x["model"] or "the owner"} for x in found]


def dashboard(con, quarter: str) -> dict:
    """What the charts show. Every one picks its rows by rank, never by name."""
    of = lambda level, extra="", *given: rows(con, f"select * from dashboard_summary where level = ? and quarter = ? {extra}", level, quarter, *given)
    total, = of("state")
    before = total["spend"] - total["reported_change_from_last_quarter"] if total["reported_change_from_last_quarter"] is not None else None
    parts = [total[k] for k in ("price_effect", "volume_effect", "held_change_from_last_quarter")]
    bridge = None if None in (before, *parts) else {
        "before": before, "now": total["spend"], "price": parts[0], "volume": parts[1], "review": parts[2],
        # The rest: drugs whose spending CMS hid in one of the two quarters
        "hidden": float(total["reported_change_from_last_quarter"]) - sum(map(float, parts))}
    quarters = rows(con, """
        with held as (
            select quarter, bool_or(held_because = 'whole state') as is_held,
                sum(spend) filter (held_because in ('data error', 'next quarter shows it was wrong')) as error
            from number_status where state = ? and status = 'held' group by 1)
        select quarter, spend, spend_index, typical_spend_index, approved_spend as approved, coalesce(error, 0) as error,
            held_spend - coalesce(error, 0) as review, coalesce(is_held, false) as is_held
        from dashboard_summary left join held using (quarter) where level = 'state' order by quarter""", FOCUS_STATE)
    named = "and name <> 'All other drugs'"
    change = "name, change_from_last_year as change, typical_change_from_last_year_pct as typical"
    types = rows(con, "select name, approved_spend as approved, spend - approved_spend as review from dashboard_summary where level = 'type' and quarter = ? and spend > 0 order by spend desc, name", quarter)
    pick = lambda what, where, order, n: rows(con, f"select {what} from dashboard_summary where level = 'drug' and quarter = ? {named} and {where} order by {order}, name limit {n}", quarter)
    return {
        "total": {k: total[k] for k in ("spend", "approved_share", *(f"{kind}change_from_last_{p}{u}" for p in ("quarter", "year") for kind in ("", "reported_") for u in ("", "_pct")),
                                        *(f"{a}_{p}{b}" for p in ("quarter", "year") for a, b in (("typical_change_from_last", "_pct"), ("last", "_direction_is_clear"))))},
        "quarters": quarters, "types": types, "bridge": bridge,
        "up": pick(change, "change_from_last_year > 0", "change_from_last_year desc", MOVERS),
        "down": pick(change, "change_from_last_year < 0", "change_from_last_year", MOVERS),
        "in_review": pick("name, held_change_from_last_year as change", "held_change_from_last_year <> 0", "abs(held_change_from_last_year) desc", IN_REVIEW),
        # A drug without spending a year ago has no percentage to compare
        "compared": pick(f"{change}, change_from_last_year_pct as mine", "change_from_last_year <> 0 and change_from_last_year_pct is not null and typical_change_from_last_year_pct is not null",
                         "abs(change_from_last_year) desc", COMPARED),
    }


def signed(index: float | None) -> str | None:
    """An index as the change from 100, rounded the way a story writes it: 56.5 is -44%."""
    if index is None:
        return None
    change = round(index - 100, 1)
    return ("+" if change > 0 else "-" if change < 0 else "") + write(change, "percent")


def story_charts(con, quarter: str, stories: list[dict]) -> None:
    """Give each story a chart of its drugs. Code picks what to show: price if that moved more over the year, otherwise prescriptions."""
    both = "select drug from number_status where state = ? and quarter in (?, ?) and status = 'approved' and spend > 0 group by drug having count(*) = 2"
    settled = {d for d, in con.execute(both, [FOCUS_STATE, quarter, shift(quarter, -4)]).fetchall()}
    drugs = sorted({d for s in stories for d in s["drugs"]} & settled)
    found = {d: [] for d in drugs}
    for r in handoff.every_quarter(con, quarter, drugs) if drugs else []:
        found[r["drug"]].append(r)
    for s in stories:
        s["charts"] = []
        for d in [d for d in s["drugs"] if d in found][:CHARTS]:
            last, far = found[d][-1], lambda v: -1 if v is None else abs(v - 100)
            what = "price" if far(last["price"]) > far(last["used"]) else "used"
            if last[what] is not None:
                s["charts"].append({"drug": d, "what": what, "base": shift(quarter, -4), "mine_text": signed(last[what]), "typical_text": signed(last[f"typical_{what}"]), "quarters": [
                    {"quarter": r["quarter"], "is_held": r["is_held"], "prescriptions": r["prescriptions"], "mine": r[what], "typical": r[f"typical_{what}"]} for r in found[d]]})


def page_data(data_dir: Path) -> dict:
    with duckdb.connect(str(data_dir / "audit.duckdb"), read_only=True) as con:
        planted = bool(con.execute("select count(*) from duckdb_tables() where schema_name = 'ops' and table_name = 'planted'").fetchone()[0])
        made = datetime.now().astimezone()
        last = rows(con, "select status, detail, finished_at from ops.runs order by started_at desc limit 1")
        if not last or last[0]["status"] == "running":
            raise RuntimeError("the pipeline is still running, or was cut off. Run it again")
        if last[0]["status"] != "complete":  # nothing in the database can be trusted to be this run's
            return {"state": STATE_NAME, "made": made, "planted": planted, "failed": plain_files(last[0]["detail"] or "no reason was recorded")}
        audited = newest_quarter(con)
        shares = {q: float(s or 0) for q, s in con.execute("select quarter, approved_share from dashboard_summary where level = 'state' and quarter <= ? order by 1", [audited]).fetchall()}
        enough = [q for q, s in shares.items() if s >= settings.MIN_APPROVED]
        shown = max(enough, default=audited)
        spend, = con.execute("select spend::double from dashboard_summary where level = 'state' and quarter = ?", [audited]).fetchone()
        data = open_data(data_dir / "audit.duckdb")
        held = findings(con, data, audited, spend)
        audit = rows(con, "select status, detail from ops.audits order by started_at desc limit 1")
        no_charts = f"the last audit didn't finish ({audit[0]['detail'] or 'it was cut off'})" if audit and audit[0]["status"] != "complete" else \
            None if enough else f"no quarter has {settings.MIN_APPROVED:.0%} of its spending approved. {name(audited)} has {shares[audited]:.1%}"
        older, = con.execute("select count(*) from number_status where state = ? and quarter < ? and held_because = 'not reviewed'", [FOCUS_STATE, audited]).fetchone()
        stories = {"written": None, "stories": [], "outdated": 0} if no_charts else insight.for_page(data_dir / "audit.duckdb", shown)
        story_charts(con, shown, stories["stories"])
        return {
            "state": STATE_NAME, "quarter": shown, "audited": audited, "audited_share": shares[audited], "min_approved": settings.MIN_APPROVED,
            "made": made, "data_from": last[0]["finished_at"], "planted": planted, "failed": None, "no_charts": no_charts, "file_notes": file_notes(con),
            "whole": whole(con, data, audited), "errors": [x for x in held if x["is_error"]], "waiting": [x for x in held if not x["is_error"]],
            "older_unreviewed": older, "released": released(con), "dashboard": None if no_charts else dashboard(con, shown),
            "insight": stories,
        }


def as_json(data: dict) -> str:
    """The data as the page embeds it. Without <, no text in it can close the script or start a tag."""
    def convert(v):
        if isinstance(v, Decimal):
            return float(v)
        if isinstance(v, (date, datetime)):
            return v.isoformat()
        raise TypeError(type(v))
    return json.dumps(data, default=convert, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")


def page(data: dict) -> str:
    out = (HERE / "page.html").read_text()
    for mark, text in (("/*STYLE*/", (HERE / "page.css").read_text()), ("/*SCRIPT*/", (HERE / "page.js").read_text()), ("/*DATA*/", as_json(data))):
        before, after = out.split(mark)
        out = before + text + after
    return out


def folder(data_dir: Path) -> Path:
    """Only pages about the real data go to reports/."""
    return ROOT / "reports" if data_dir.resolve() == (ROOT / "data").resolve() else data_dir / "reports"


def build(data_dir: Path) -> Path:
    data, out = page_data(data_dir), folder(data_dir)
    if data["failed"]:  # point to the last page that has numbers
        data["last_good"] = max((p.name for p in out.glob("20*.html") if not p.stem.endswith("stopped")), default=None)
    html = page(data)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{data['made']:%Y-%m-%d_%H%M%S}_{'stopped' if data['failed'] else data['quarter']}.html"
    path.write_text(html)
    (out / "latest.html").write_text(html)
    return path


def refresh(data_dir: Path) -> None:
    """Make a page at the end of another command. That command's work is done, so a problem here only gets a message."""
    try:
        print(f"Report: {build(data_dir)}")
    except Exception as e:
        print(f"No new report: {e}", file=sys.stderr)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", type=Path, default=ROOT / "data")
    p.add_argument("--open", action="store_true", dest="show", help="open the page in your browser")
    a = p.parse_args()
    try:
        path = build(a.data_dir)
    except RuntimeError as e:
        print(f"STOPPED: {e}", file=sys.stderr)
        return 1
    print(path)
    if a.show:
        webbrowser.open(path.resolve().as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
