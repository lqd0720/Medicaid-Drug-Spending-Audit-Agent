"""Settle the numbers that wait for a person: python -m agent.human. Plain code, no model, free.

It shows one number at a time, largest first, with why it was flagged and what the audit agent found. You approve it,
call it an error or skip it. A skipped number stays held. Each decision is saved at once, so you can stop at any time,
and the approved numbers are released when you do.

  python -m agent.human --list              only list what waits
  python -m agent.human --drug Humira       every flagged number of one drug, also to change an earlier decision
"""
import argparse
import json
import sys
from pathlib import Path

import duckdb

from pipeline.config import FOCUS_STATE, ROOT
from pipeline.load import connect
from pipeline.run import run_dbt
from report.build import refresh

from . import packet, rules, settings
from .causes import ALL_CAUSES, CAUSES
from .checks import cause_problem, evidence_problems
from .data import open_data
from .run import newest_quarter, whole_quarters

NEEDS_OTHER = ("switched_drug", "wrong_drug")


def dicts(con, sql: str, given: dict) -> list[dict]:
    cur = con.execute(sql, given)
    names = [c[0] for c in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def money(v) -> str:
    return "not shown by CMS" if v is None else f"${v / 1_000_000:,.2f}M"


def waiting(con, quarter: str, drug: str | None = None) -> list[dict]:
    """What a person can settle: this quarter first, then older ones, largest first. For one drug, everything flagged."""
    out = [{"drug": None, "quarter": q, "fingerprint": x["fingerprint"], "spend": None, "status": "held", "decided_by": x["decided_by"]}
           for q, x in whole_quarters(con, quarter).items() if x["verdict"] == "unclear"] if drug is None else []
    out += dicts(con, """
        select s.drug, s.quarter, s.fingerprint, m.spend, m.spend_last_quarter, m.spend_last_year, s.status, s.decided_by, s.verdict, s.cause
        from number_status s join metrics_state_drug_quarter m using (state, drug, quarter)
        where s.state = $state and s.held_because is distinct from 'whole state'
            and case when $drug is null then s.held_because = 'needs a person' else s.drug = $drug and s.flags > 0 end
        order by s.quarter = $quarter desc, greatest(coalesce(m.spend, 0), coalesce(m.spend_last_quarter, 0)) desc, s.drug, s.quarter""",
        {"state": FOCUS_STATE, "drug": drug, "quarter": quarter})
    for x in out:
        key = {"state": FOCUS_STATE, "drug": x["drug"], "quarter": x["quarter"]}
        x["flags"] = [r["reason"] for r in dicts(con, "select reason from flags where state = $state and drug = $drug and quarter = $quarter order by check_name", key)]
        x["rule"] = rules.answer(con, x["drug"], x["quarter"])
        found = dicts(con, """select * from ops.decisions where decided_by = 'agent' and state = $state and drug is not distinct from $drug
            and quarter = $quarter and fingerprint = $mark order by decided_at desc limit 1""", key | {"mark": x["fingerprint"]})
        x["agent"] = found[0] if found else None
        by = con.execute("""select model from ops.decisions where decided_by = 'person' and state = $state and drug is not distinct from $drug
            and quarter = $quarter and fingerprint = $mark order by decided_at desc limit 1""", key | {"mark": x["fingerprint"]}).fetchone()
        x["by"] = by and by[0]
    return out


def doubt(data, x: dict) -> str | None:
    """Why the agent's reason for approving this doesn't hold, checked again now, or None."""
    a = x["agent"]
    if not x["drug"] or a is None or a["agent_verdict"] != "approve":
        return None
    return cause_problem(data, packet.Number("n1", x["drug"], x["quarter"]),
                         {"verdict": "approve", "cause": a["agent_cause"], "other_drug": a["other_drug"] or "", "notices": json.loads(a["notices"])})


def card(x: dict) -> str:
    """One number, as a person reads it."""
    out = [f"{x['drug'] or 'Every drug'}, {x['quarter']}"]
    if x["drug"]:
        out.append(f"  Spending: {money(x['spend'])}. Last quarter: {money(x['spend_last_quarter'])}. A year ago: {money(x['spend_last_year'])}")
    if x["decided_by"] == "person":
        out.append(f"  {x['by'] or 'You'} decided before: {x['verdict']}, {ALL_CAUSES[x['cause']]}")
    out += [f"  Flagged: {f}" for f in x["flags"]]
    verdict, cause = x["rule"]
    out.append(f"  The simple rules say: {verdict}, {ALL_CAUSES.get(cause, cause)}")
    a = x["agent"]
    if a is None:
        return "\n".join([*out, "  The agent hasn't reviewed it"])
    out.append(f"  It came to you because: {a['to_person']}" if a["to_person"] else "  The agent was sure of its answer")
    if x.get("doubt") and x["doubt"] != a["to_person"]:
        out.append(f"  Careful, the agent's reason doesn't hold: {x['doubt']}")
    if a["agent_verdict"] is None:
        return "\n".join([*out, "  The agent gave no usable answer"])
    other = f" ({a['other_drug']})" if a["other_drug"] else ""
    out += [f"  The agent says: {a['agent_verdict']}, {ALL_CAUSES[a['agent_cause']]}{other}", f"    {a['explanation']}"]
    out += [f"    - {e['column']} = {e['value'] or 'blank'} for {e['row']}: {e['shows']}" for e in json.loads(a["evidence"])]
    out += [f"    - Notice {n['doc_id']}: \"{n['quote']}\"" for n in json.loads(a["notices"])]
    return "\n".join(out)


def ask_cause(read, verdict: str, suggested: str | None) -> str:
    causes = list(CAUSES[verdict])
    for i, c in enumerate(causes, 1):
        print(f"    {i}. {CAUSES[verdict][c]}")
    default = causes.index(suggested) + 1 if suggested in causes else None
    while True:
        said = read(f"  Why? Number{f', or Enter for {default}' if default else ''}: ").strip()
        if not said and default:
            return suggested
        if said.isdecimal() and 1 <= int(said) <= len(causes):
            return causes[int(said) - 1]


def ask_other(read, drugs: set[str], suggested: str | None) -> str | None:
    names = {d.lower(): d for d in drugs}
    while True:
        said = read(f"  Which other drug? {f'Enter for {suggested}' if suggested else 'Enter if you are not sure'}: ").strip()
        if not said:
            return suggested
        if said.lower() in names:
            return names[said.lower()]
        print("  No drug has that name in the data")


def save(data_dir: Path, x: dict, verdict: str, cause: str, other: str | None) -> None:
    """Keep the decision. The agent's evidence comes along only if the person agrees with its answer."""
    a = x["agent"] or {}
    agrees = (verdict, cause) == (a.get("agent_verdict"), a.get("agent_cause")) and (cause not in NEEDS_OTHER or other == a.get("other_drug"))
    kept = a if agrees else {}
    with connect(data_dir) as con:
        con.execute("""insert into ops.decisions by name select 'person' as decided_by, $state as state, $drug as drug, $quarter as quarter,
                $mark as fingerprint, $verdict as verdict, $cause as cause, $other as other_drug, $official as official, $evidence as evidence,
                $notices as notices, $explanation as explanation, $agent_verdict as agent_verdict, $agent_cause as agent_cause, $run as run_id""",
            {"state": FOCUS_STATE, "drug": x["drug"], "quarter": x["quarter"], "mark": x["fingerprint"], "verdict": verdict, "cause": cause,
             "other": other, "official": kept.get("official") or False, "evidence": kept.get("evidence") or "[]", "notices": kept.get("notices") or "[]",
             "explanation": kept.get("explanation"), "agent_verdict": a.get("agent_verdict"), "agent_cause": a.get("agent_cause"), "run": a.get("run_id")})


def on_behalf(data_dir: Path, by: str, decisions: list[dict]) -> None:
    """Save decisions that someone else made because the owner asked them to. They count like a person's, so the owner can
    still change them, but they name who made them and are never passed on as "a person approved it".

    Each one has a drug, quarter, verdict, cause, other_drug, explanation and evidence. Every figure is looked up first."""
    with duckdb.connect(str(data_dir / "audit.duckdb"), read_only=True) as con:
        waits = {(x["drug"], x["quarter"]): x for d in {d["drug"] for d in decisions} for x in waiting(con, "", d)}
    data = open_data(data_dir / "audit.duckdb")
    for d in decisions:
        # The whole drug as one case, so that every quarter's tables can be cited
        numbers = [{"drug": d["drug"], "quarter": q} for q in sorted({o["quarter"] for o in decisions if o["drug"] == d["drug"]})]
        case = packet.build(data, "case", numbers)
        number = next(n.id for n in case.numbers if n.quarter == d["quarter"])
        if problems := evidence_problems(data, case, d | {"number": number}):
            raise ValueError(f"{d['drug']}, {d['quarter']}: " + "; ".join(problems))
        d["evidence"] = [e | {"table": case.tables[e["table"]].title} for e in d["evidence"]]
        assert d["cause"] in CAUSES[d["verdict"]] and (d["drug"], d["quarter"]) in waits
    with connect(data_dir) as con:
        for d in decisions:
            x = waits[d["drug"], d["quarter"]]
            a = x["agent"] or {}
            con.execute("""insert into ops.decisions by name select 'person' as decided_by, ? as model, ? as state, ? as drug, ? as quarter,
                    ? as fingerprint, ? as verdict, ? as cause, ? as other_drug, false as official, ? as evidence, '[]' as notices, ? as explanation,
                    ? as agent_verdict, ? as agent_cause, ? as run_id""",
                [by, FOCUS_STATE, d["drug"], d["quarter"], x["fingerprint"], d["verdict"], d["cause"], d.get("other_drug"),
                 json.dumps(d["evidence"]), d["explanation"], a.get("agent_verdict"), a.get("agent_cause"), a.get("run_id")])
    run_dbt(data_dir, "number_status+")


def settle(data_dir: Path, x: dict, tables, drugs: set[str], read) -> str | None:
    """Ask about one number until it is settled or skipped. Returns the verdict, or None."""
    choices = "[a]pprove, [e]rror, [s]kip, [t]ables, [q]uit: " if x["drug"] else "[e]rror, [s]kip, [t]ables, [q]uit (a whole quarter can't be approved here): "
    while True:
        said = read(f"  {choices}").strip().lower()[:1]
        if said == "q":
            raise EOFError
        if said == "s":
            return None
        if said == "t":
            print(tables(x))
        elif said == "e" or (said == "a" and x["drug"]):
            verdict = "approve" if said == "a" else "data error"
            a = x["agent"] or {}
            # A reason that failed the checks can still be chosen, but not by pressing Enter
            cause = ask_cause(read, verdict, a.get("agent_cause") if a.get("agent_verdict") == verdict and not x["doubt"] else None)
            other = ask_other(read, drugs, a.get("other_drug") if a.get("agent_cause") == cause else None) if cause in NEEDS_OTHER else None
            save(data_dir, x, verdict, cause, other)
            return verdict


def run(data_dir: Path, drug: str | None = None, only_list: bool = False, read=input) -> int:
    db = data_dir / "audit.duckdb"
    share = "select approved_spend::double, spend::double from dashboard_summary where level = 'state' and quarter = ?"
    with duckdb.connect(str(db), read_only=True) as con:
        if con.execute("select status from ops.runs order by started_at desc limit 1").fetchone() != ("complete",):
            print("STOPPED: the last pipeline run didn't finish", file=sys.stderr)
            return 1
        quarter = newest_quarter(con)
        drugs = {d for d, in con.execute("select distinct drug from number_status where state = ?", [FOCUS_STATE]).fetchall()}
        if drug is not None and (drug := {d.lower(): d for d in drugs}.get(drug.lower())) is None:
            print("No drug has that name in the data", file=sys.stderr)
            return 1
        cases = waiting(con, quarter, drug)
        approved, total = con.execute(share, [quarter]).fetchone()
    need = settings.MIN_APPROVED * total
    print(f"{quarter}: {approved / total:.1%} of spending is approved. The insight agent needs {settings.MIN_APPROVED:.0%}"
          + (f", which takes {money(need - approved)} more." if approved < need else ", so it can run."))
    print(f"{len(cases)} numbers " + (f"of {drug} were flagged." if drug else f"wait for you, {sum(x['quarter'] == quarter for x in cases)} of them from this quarter.") + "\n")
    if only_list:
        for x in cases:
            said = x["agent"] and x["agent"]["agent_verdict"]
            print(f"  {x['drug'] or 'Every drug'}, {x['quarter']}: {money(x['spend'])}. The agent says: {said or 'nothing'}" + (f", {ALL_CAUSES[x['agent']['agent_cause']]}" if said else ""))
        return 0

    data = open_data(db) if cases else None
    tables = lambda x: packet.text(packet.build(data, "case", [{"drug": x["drug"], "quarter": x["quarter"]}])).split("\n", 2)[2]
    reached, saved = approved >= need, 0
    try:
        for i, x in enumerate(cases, 1):
            x["doubt"] = doubt(data, x)
            print(f"{i} of {len(cases)}. {card(x)}")
            verdict = settle(data_dir, x, tables, drugs, read)
            saved += verdict is not None
            if x["drug"] and x["quarter"] == quarter:
                approved += float(x["spend"] or 0) * ((verdict == "approve") - (verdict is not None and x["status"] == "approved"))
            print(f"  {'Skipped: it stays held' if verdict is None else 'Saved'}. {approved / total:.1%} approved\n")
            if approved >= need and not reached:
                reached = True
                print("That is enough for the insight agent. You can stop here with q; the rest stays held.\n")
    except (EOFError, KeyboardInterrupt):
        print("\nStopped.")
    if saved:
        print(f"Applying {saved} decisions...")
        run_dbt(data_dir, "number_status+")
        with duckdb.connect(str(db), read_only=True) as con:
            approved, total = con.execute(share, [quarter]).fetchone()
        print(f"{quarter}: {approved / total:.1%} of spending is approved now.")
        print("The stories on the page don't know about this yet. For new ones, about a cent: python -m agent.insight")
        refresh(data_dir)
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", type=Path, default=ROOT / "data")
    p.add_argument("--drug", help="every flagged number of this drug, whoever decided it")
    p.add_argument("--list", action="store_true", dest="only_list", help="list what waits and ask nothing")
    a = p.parse_args()
    return run(a.data_dir, a.drug, a.only_list)


if __name__ == "__main__":
    sys.exit(main())
