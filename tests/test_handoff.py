"""From the audit agent to the insight agent: what is saved, when it expires, and what may be passed on.

A stand-in answers instead of the model, so no test costs money.
"""
import json
import re
import shutil
from datetime import datetime

import anthropic
import duckdb
import httpx2
import pytest
from conftest import Cms
from test_agent import use
from test_flags import OZEMPIC, WEGOVY, ZEPBOUND, pick, scale

from agent import handoff, settings
from agent import run as audit
from agent.checks import EXPLAINS
from agent.data import open_data
from evaluation import build, plant, reveal
from evaluation.build import copy_data
from evaluation.cases import Case, Number
from pipeline import documents
from pipeline.load import connect
from pipeline.run import run, run_dbt

LAST = "2026-Q2"
SECRET = 7654321.09  # a held number's spending
GAP = 4321098.76     # another one, in the middle of the history of a drug whose background is passed on


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """Illinois in the last quarter: Ozempic's spending is wrong, and Zepbound's price halved a year ago in every
    state, which no check flags, but its number for 2025-Q4 is wrong. Wegovy fell the quarter before, when its coverage ended."""
    cms = Cms(tmp_path_factory.mktemp("made"))
    row = pick(cms.rows["sdud_2026"], "IL", "2", OZEMPIC)
    row[12] = row[13] = f"{SECRET:.2f}"
    for q in "12":
        scale(pick(cms.rows["sdud_2026"], "IL", q, WEGOVY), volume=0.05)
    for year, quarters in ((2025, "34"), (2026, "12")):
        for row in cms.rows[f"sdud_{year}"]:
            if row[2] == ZEPBOUND and row[7] in quarters:
                scale(row, spend=0.5)
        for row in cms.rows[f"nadac_{year}"]:
            if row[1] == ZEPBOUND and (int(row[3][:2]) + 2) // 3 in map(int, quarters):
                row[2] = str(float(row[2]) * 0.5)
    row = pick(cms.rows["sdud_2025"], "IL", "4", ZEPBOUND)
    row[12] = row[13] = f"{GAP:.2f}"
    cms.publish()
    run(cms.dir, download=False)
    with duckdb.connect(str(cms.dir / "audit.duckdb")) as con:
        documents.create_tables(con)
        documents.save(con, cms.dir, {"state": "IL", "title": "Pharmacy update", "url": "https://illinois.gov/a", "body": b"<p>",
                                      "pages": ["Wegovy is no longer covered for weight loss from January 1, 2026."],
                                      "published": datetime(2025, 12, 15).date()}, datetime.now())
        documents.match_flags(con)
    return cms


@pytest.fixture
def cms(made, tmp_path):
    """A fresh copy for each test, so that one test's decisions don't reach another."""
    copy = Cms(tmp_path)
    copy.rows = {name: [list(r) for r in rows] for name, rows in made.rows.items()}
    shutil.copytree(made.dir, tmp_path, dirs_exist_ok=True)
    return copy


def figure(row, column, value):
    return {"table": "T1", "row": row, "column": column, "value": value, "shows": f"It was {SECRET}"}


def says(prompt):
    """What the stand-in decides. It quotes the held number wherever it can."""
    asked = prompt.split("\n")[1]
    shown = lambda q, c: next(line for line in prompt.split("## T1.")[1].split("\n") if line.startswith(q)).split(" | ")[
        prompt.split("## T1.")[1].split("\n")[1].split(" | ").index(c)]
    if "Wegovy" in asked:
        doc = re.search(r"\n(\w{12}) \| 2025-12-15", prompt).group(1)
        return {"verdict": "approve", "cause": "coverage_change", "notices": [{"doc_id": doc, "quote": "no longer covered for weight loss"}],
                "evidence": [figure("2026-Q1", "spend_change_pct", "-95"), figure("2026-Q1", "price_change_pct", shown("2026-Q1", "price_change_pct"))]}
    return {"verdict": "data error", "cause": "wrong_price", "notices": [],
            "evidence": [figure(LAST, "spend_millions", "7.654"), figure(LAST, "typical_price_change_pct", "0")]}


@pytest.fixture
def model(monkeypatch):
    """Replaces the paid service. model.asked counts the calls."""
    class Model:
        asked, status, decide = 0, 200, staticmethod(says)

    def answer(request):
        Model.asked += 1
        if Model.status != 200:
            return httpx2.Response(Model.status, json={"type": "error", "error": {"type": "x", "message": "x"}})
        prompt = json.loads(request.content)["messages"][0]["content"]
        said = Model.decide(prompt)
        found = [{"number": f"n{i}", "other_drug": "", "explanation": f"Spending was {SECRET}", **x} for i, x in enumerate(said if isinstance(said, list) else [said], 1)]
        return httpx2.Response(200, json={
            "id": "m", "type": "message", "role": "assistant", "model": json.loads(request.content)["model"], "stop_reason": "tool_use", "stop_sequence": None,
            "content": [use("submit_findings", findings=found)], "usage": {"input_tokens": 1000, "output_tokens": 100}})

    client = anthropic.Anthropic(api_key="test", max_retries=0, base_url="http://offline.test",
                                 http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(answer)))
    monkeypatch.setattr(anthropic, "Anthropic", lambda **_: client)
    return Model


def status(cms, drug, quarter=LAST):
    with duckdb.connect(str(cms.dir / "audit.duckdb"), read_only=True) as con:
        return con.execute("select status, held_because, decided_by from number_status where state = 'IL' and drug = ? and quarter = ?", [drug, quarter]).fetchone()


def person(cms, drug, quarter, verdict, cause):
    with connect(cms.dir) as con:
        con.execute("""insert into ops.decisions by name select 'person' as decided_by, now() - interval 1 day as decided_at, state, drug, quarter, fingerprint,
            ? as verdict, ? as cause, '[]' as evidence, '[]' as notices from number_status where state = 'IL' and drug = ? and quarter = ?""", [verdict, cause, drug, quarter])
    run_dbt(cms.dir, "number_status+")


def test_the_handoff_passes_causes_and_never_a_held_value(cms, model):
    db = cms.dir / "audit.duckdb"
    with pytest.raises(handoff.NotReady, match="hasn't finished a review"):
        handoff.build(db)
    assert audit.run(cms.dir, 1.0) == 0
    assert status(cms, "Wegovy", "2026-Q1") == ("approved", None, "agent")
    assert status(cms, "Ozempic") == ("held", "data error", "agent")
    h = handoff.build(db)
    assert h["quarter"] == LAST
    reason, = [r for r in h["reasons"] if r["drug"] == "Wegovy"]
    assert (reason["cause"], reason["certainty"], reason["checks"]) == ("coverage_change", "backed by an official source", ["spend_change"])
    assert {f["column"] for f in reason["figures"]} == {"spend_change_pct", "price_change_pct"}
    assert reason["notices"][0]["url"] == "https://illinois.gov/a"
    assert {"drug": "Ozempic", "quarter": LAST, "why": "likely data error: spending is wrong for the quantity"} in h["held"]
    # Wegovy's fall is explained and Ozempic is held. Zepbound's yearly change is approved but unexplained
    background = {t.drug for t in h["tables"].values()} - {None}
    assert "Zepbound" in background and "Ozempic" not in background and h["explained"] == ["Wegovy"]
    assert not [t.title for t in h["tables"].values() for r in t.rows if t.columns[0] == "quarter" and r[0] > h["quarter"]]
    assert {"drug": "Zepbound", "quarter": "2025-Q4", "why": "waiting for a person to review"} in h["held"]
    assert "possible explanation" in handoff.text(h)
    # The held numbers, in every form the tables could show them, and the agent's own sentences, which quote one
    sent = (json.dumps(h, default=str) + handoff.text(h)).replace(",", "")
    assert not [v for v in ("7654321", "7654.3", "7.654", "7.7 million", "4321098", "4321.1", "4.321", "4.3 million", "Spending was", "It was") if v in sent]


def test_a_figure_that_shows_a_held_number_is_left_out(cms, model):
    model.decide = staticmethod(lambda prompt: says(prompt) | ({"evidence": [*says(prompt)["evidence"], figure(LAST, "spend_millions", re.search(
        rf"\n{LAST} \| ([\d.]+)", prompt).group(1))]} if "Wegovy" in prompt.split("\n")[1] else {}))
    assert audit.run(cms.dir, 1.0) == 0
    person(cms, "Wegovy", LAST, "data error", "wrong_price")  # not flagged, so this changes nothing
    assert len(handoff.build(cms.dir / "audit.duckdb")["reasons"][0]["figures"]) == 3
    with connect(cms.dir) as con:  # now that quarter's number is held after all
        con.execute("update number_status set status = 'held' where state = 'IL' and drug = 'Wegovy' and quarter = ?", [LAST])
    assert len(handoff.build(cms.dir / "audit.duckdb")["reasons"][0]["figures"]) == 2


def test_decisions_are_reused_until_the_number_changes(cms, model):
    audit.run(cms.dir, 1.0)
    asked = model.asked
    run(cms.dir, download=False)
    assert status(cms, "Wegovy", "2026-Q1")[0] == "approved"  # a pipeline run keeps decisions
    with pytest.raises(handoff.NotReady, match="hasn't finished a review"):
        handoff.build(cms.dir / "audit.duckdb")
    assert audit.run(cms.dir, 1.0) == 0 and model.asked == asked  # nothing changed, so nothing is asked
    handoff.build(cms.dir / "audit.duckdb")
    scale(pick(cms.rows["sdud_2025"], "IL", "4", WEGOVY), volume=1.02)  # CMS revises the quarter before
    cms.publish("sdud_2025")
    run(cms.dir, download=False)
    assert status(cms, "Wegovy", "2026-Q1") == ("held", "not reviewed", None)


def test_a_person_beats_the_agent(cms, model):
    person(cms, "Wegovy", "2026-Q1", "data error", "incomplete_drug")
    with connect(cms.dir) as con:  # an approval by the agent, made later
        con.execute("""insert into ops.decisions by name select 'agent' as decided_by, state, drug, quarter, fingerprint, 'approve' as verdict, 'use_change' as cause
            from number_status where state = 'IL' and drug = 'Wegovy' and quarter = '2026-Q1'""")
    run_dbt(cms.dir, "number_status+")
    assert status(cms, "Wegovy", "2026-Q1") == ("held", "data error", "person")
    person(cms, "Ozempic", LAST, "approve", "price_change")
    assert status(cms, "Ozempic") == ("approved", None, "person")


def test_a_wrong_earlier_quarter_is_held_even_without_a_flag(cms):
    assert status(cms, "Wegovy", "2025-Q4") == ("approved", None, None)
    person(cms, "Wegovy", "2026-Q1", "approve", "earlier_quarter_wrong")
    assert status(cms, "Wegovy", "2026-Q1")[0] == "approved"
    assert status(cms, "Wegovy", "2025-Q4") == ("held", "next quarter shows it was wrong", None)


def test_one_drug_cannot_release_a_quarter_held_as_a_whole(cms):
    for row in cms.rows["sdud_2026"]:
        if row[1] == "IL" and row[7] == "2":
            scale(row, volume=0.6)
    cms.publish("sdud_2026")
    run(cms.dir, download=False)
    person(cms, "Zepbound", LAST, "approve", "use_change")
    assert status(cms, "Zepbound")[:2] == ("held", "whole state")
    with duckdb.connect(str(cms.dir / "audit.duckdb"), read_only=True) as con:
        assert audit.newest_quarter(con) == "2026-Q1"
        numbers = audit.to_review(con, "2026-Q1")
    assert (numbers[0]["drug"], numbers[0]["quarter"]) == (None, LAST)  # one case, not one for each drug
    assert all(n["quarter"] != LAST for n in numbers[1:])


def test_failures_are_not_saved_as_decisions(cms, model):
    model.status = 529
    assert audit.run(cms.dir, 1.0) == 1
    with pytest.raises(handoff.NotReady, match="hasn't finished a review"):
        handoff.build(cms.dir / "audit.duckdb")
    model.status, asked = 200, model.asked
    assert audit.run(cms.dir, 0.001) == 0 and model.asked == asked  # no money for even one call
    assert status(cms, "Ozempic")[1] == "not reviewed"
    assert audit.run(cms.dir, 1.0) == 0 and status(cms, "Ozempic")[1] == "data error"


def test_too_little_approved_stops_the_insight_agent(cms, model, monkeypatch):
    audit.run(cms.dir, 1.0)
    monkeypatch.setattr(settings, "MIN_APPROVED", 0.999)
    with pytest.raises(handoff.NotReady, match="not enough is approved"):
        handoff.build(cms.dir / "audit.duckdb")


def test_the_test_copies_start_without_decisions(cms, tmp_path_factory):
    person(cms, "Wegovy", "2026-Q1", "approve", "use_change")
    target = tmp_path_factory.mktemp("copy") / "a"
    copy_data(cms.dir, target)
    with duckdb.connect(str(target / "audit.duckdb"), read_only=True) as con:
        assert con.execute("select count(*) from ops.decisions").fetchone() == (0,)


def test_the_demo_keeps_real_decisions_but_none_for_a_planted_error(cms, tmp_path_factory, monkeypatch):
    person(cms, "Wegovy", "2026-Q1", "approve", "use_change")
    target = tmp_path_factory.mktemp("copy") / "demo"
    copy_data(cms.dir, target, decisions=True)

    class Case:
        numbers = [type("Number", (), {"drug": "Wegovy", "quarter": "2026-Q1"})]
    with pytest.raises(RuntimeError, match="an old decision still covers Wegovy"):  # nothing is planted yet, so it still counts
        build.check_demo([Case], target)
    with duckdb.connect(str(target / "audit.duckdb")) as con:  # plant: Wegovy's spending ten times too high
        assert con.execute("select count(*) from ops.decisions").fetchone() == (1,)
        plant.scale(con, "Wegovy", "2026-Q1", spend=10)
    run(target, download=False)
    monkeypatch.setattr(build, "MIN_APPROVED", 0.0)
    assert "enough for the stories" in build.check_demo([Case], target)
    monkeypatch.setattr(build, "MIN_APPROVED", 1.01)
    with pytest.raises(RuntimeError, match="Plant the errors in smaller drugs"):
        build.check_demo([Case], target)


def test_a_change_from_a_held_quarter_is_blank_too(cms):
    """An approved number and its change in percent are enough to work out the held number before it."""
    person(cms, "Zepbound", "2026-Q1", "approve", "earlier_quarter_wrong")
    shown = lambda **kind: open_data(cms.dir / "audit.duckdb", **kind).execute(
        "select spend, spend_change_pct from drug_quarters where state = 'IL' and drug = 'Zepbound' and quarter = '2026-Q1'").fetchone()
    assert shown()[1] is not None
    assert shown(approved_only=True) == (shown()[0], None)


def test_every_held_illinois_number_is_blank_for_the_insight_agent(cms):
    person(cms, "Zepbound", "2026-Q1", "approve", "earlier_quarter_wrong")
    masked = open_data(cms.dir / "audit.duckdb", approved_only=True)
    with duckdb.connect(str(cms.dir / "audit.duckdb"), read_only=True) as con:
        held = con.execute("select drug, quarter from number_status where state = 'IL' and status = 'held'").fetchall()
    assert len(held) >= 3
    # Every column but these, so a new one can't be forgotten
    known = {"state", "drug", "drug_type", "quarter", "enrollment", "first_reported", "is_new"}
    values = [c for c, *_ in masked.execute("describe drug_quarters").fetchall() if c not in known]
    for drug, quarter in held:
        for table, columns, where in (("drug_quarters", values, "state = 'IL' and"), ("illinois_rows", ("units", "prescriptions", "spend", "price_per_unit"), "")):
            shown, = masked.execute(f"select count(coalesce({', '.join(f'{c}::varchar' for c in columns)})) from {table} where {where} drug = ? and quarter = ?", [drug, quarter]).fetchone()
            assert shown == 0, (table, drug, quarter)


def test_a_small_cause_does_not_hide_a_larger_change(cms):
    """Wegovy fell 95% in 2026-Q1. A cause for a small rise elsewhere in the year must not stand in for it."""
    with connect(cms.dir) as con:
        moved = [{"drug": "Wegovy", "change_from_last_year": con.execute("select (spend - spend_last_year)::double from metrics_state_drug_quarter where state = 'IL' and drug = 'Wegovy' and quarter = ?", [LAST]).fetchone()[0]}]
        con.execute("update number_status set status = 'approved' where state = 'IL' and drug = 'Wegovy'")
        reason = lambda q: [{"drug": "Wegovy", "quarter": q, "explains_spending": True}]
        assert handoff.accounted_for(con, moved, reason("2026-Q1"), "2025-Q2") == {"Wegovy"}
        assert handoff.accounted_for(con, moved, reason("2025-Q3"), "2025-Q2") == set()  # that quarter hardly moved
        con.execute("update number_status set status = 'held' where state = 'IL' and drug = 'Wegovy' and quarter = '2025-Q4'")
        assert handoff.accounted_for(con, moved, reason("2026-Q1"), "2025-Q2") == set()  # measured from a held number


def test_an_official_source_always_comes_along(cms):
    released = {"drug": "Wegovy", "quarter": "2026-Q1", "checks": ["spend_change"], "cause": "coverage_change", "other_drug": "Ozempic",
                "decided_by": "agent", "official": True, "evidence": "[]", "notices": json.dumps([{"doc_id": "other", "quote": "x"}])}
    with connect(cms.dir) as con:
        con.execute("drop table if exists drug_status")
        con.execute("""create table drug_status as select 'Wegovy' as drug, 'SOPN' as form, 'not preferred' as status, null::varchar as note,
            unnest([date '2026-01-01', date '2025-04-01']) as first_listed, false as since_first_saved_list, 'https://illinois.gov/list' as url""")
        r = handoff.reason(con, None, released, LAST)
    assert [(x["since"], x["url"]) for x in r["drug_list"]] == [("2026-01-01", "https://illinois.gov/list")]
    assert r["other_drug"] is None and r["notices"] == []  # neither belongs to this cause and drug


def test_one_drug_is_one_case_and_can_be_reviewed_again(cms, model):
    prompts = []

    def every_number(prompt):
        prompts.append(re.findall(r"^- n\d: (.+), (\d{4}-Q\d)$", prompt, re.M))
        return [{"verdict": "data error", "cause": "wrong_price", "notices": [], "evidence": [
            {"table": t, "row": q, "column": c, "value": v, "shows": "x"} for t, c, v in cells(prompt, q)]} for _, q in prompts[-1]]

    def cells(prompt, quarter):
        lines = prompt.split("## T1.")[1].split("\n")
        shown = dict(zip(lines[1].split(" | "), next(x for x in lines if x.startswith(quarter)).split(" | ")))
        return [("T1", c, shown[c]) for c in ("spend_millions", "row_count")]

    model.decide = staticmethod(every_number)
    held = [("Zepbound", "2025-Q4"), ("Zepbound", "2026-Q1")]
    assert [status(cms, *n)[1] for n in held] == ["not reviewed"] * 2
    assert audit.run(cms.dir, 1.0) == 0
    assert held in prompts and len({tuple(p) for p in prompts}) == len({p[0][0] for p in prompts})  # one case per drug, quarters in order
    assert [status(cms, *n) for n in held] == [("held", "data error", "agent")] * 2

    person(cms, *held[0], "approve", "use_change")
    prompts.clear()
    assert audit.run(cms.dir, 1.0) == 0 and prompts == []       # decided numbers are not paid for twice
    assert audit.run(cms.dir, 1.0, again=["Zepbound"]) == 0 and prompts == [held[1:]]  # only what the agent decided
    assert status(cms, *held[0]) == ("approved", None, "person")
    assert audit.run(cms.dir, 1.0, again=["Nothing"]) == 1 and len(prompts) == 1


def test_a_stricter_check_also_reaches_earlier_approvals(cms, model, monkeypatch):
    assert audit.run(cms.dir, 1.0) == 0
    calls, held = model.asked, status(cms, "Ozempic")
    assert status(cms, "Wegovy", "2026-Q1") == ("approved", None, "agent")
    assert audit.run(cms.dir, 1.0) == 0 and status(cms, "Wegovy", "2026-Q1")[0] == "approved"  # nothing changed
    monkeypatch.setitem(EXPLAINS, "coverage_change", set())
    assert audit.run(cms.dir, 1.0) == 0 and model.asked == calls  # code alone: nothing is paid for
    assert status(cms, "Wegovy", "2026-Q1") == ("held", "needs a person", "agent") and status(cms, "Ozempic") == held
    person(cms, "Wegovy", "2026-Q1", "approve", "coverage_change")
    count = lambda: duckdb.connect(str(cms.dir / "audit.duckdb"), read_only=True).execute("select count(*) from ops.decisions").fetchone()
    before = count()
    assert audit.run(cms.dir, 1.0) == 0 and count() == before  # a person's approval is not checked again
    assert status(cms, "Wegovy", "2026-Q1") == ("approved", None, "person")


def test_a_halved_price_reads_as_half(made):
    """The percentage people see is the plain change. Zepbound's price halved in every state, at the same use."""
    with duckdb.connect(str(made.dir / "audit.duckdb"), read_only=True) as con:
        mine, typical = con.execute("select price_change_pct, peer_price_change_pct from metrics_state_drug_quarter where state = 'IL' and drug = 'Zepbound' and quarter = '2025-Q3'").fetchone()
    assert (mine, typical) == (pytest.approx(-0.5, abs=0.02), pytest.approx(-0.5, abs=0.02))


def test_the_answer_key_is_compared_with_new_answers_only(cms, model):
    def key(cause):
        return [Case("An error", "planted", "easy", "-", "a", (Number("Ozempic", LAST, "data error", (cause,)),), "")]

    root = cms.dir.parent / f"{cms.dir.name}-demo"
    root.mkdir()
    (root / "a").symlink_to(cms.dir)
    with connect(cms.dir) as con:
        con.execute("create or replace table ops.planted as select now() as planted_at")
    r, = reveal.compare(root, key("wrong_price"))
    assert r["agent"] is None and not r["right"] and r["held"]  # not reviewed yet
    assert audit.run(cms.dir, 1.0) == 0
    r, = reveal.compare(root, key("wrong_price"))
    assert r["agent"] == ("data error", "wrong_price") and r["right"] and r["held"] and r["rules"][0] == "data error"
    assert not reveal.compare(root, key("duplicate_rows"))[0]["right"]  # the right verdict for the wrong reason
    with connect(cms.dir) as con:
        con.execute("create or replace table ops.planted as select now() as planted_at")
    assert reveal.compare(root, key("wrong_price"))[0]["agent"] is None  # an answer from before the error was planted doesn't count
