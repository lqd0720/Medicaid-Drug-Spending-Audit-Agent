"""The command a person settles doubtful numbers with. Made-up data; the answers a person would type come from a list."""
import json

import duckdb
import pytest
from test_flags import OZEMPIC, pick, scale
from test_handoff import LAST, cms, made, model, person, says, status  # noqa: F401

from agent import handoff, human, settings
from agent import run as audit
from pipeline.load import connect
from pipeline.run import run


def types(*said):
    """What the person types. Running out of answers is the same as closing the window."""
    left = list(said)

    def read(prompt):
        if not left:
            raise EOFError
        return left.pop(0)
    read.left = left
    return read


def latest(cms, drug):
    with duckdb.connect(str(cms.dir / "audit.duckdb"), read_only=True) as con:
        cur = con.execute("select * from ops.decisions where decided_by = 'person' and drug = ? order by decided_at desc limit 1", [drug])
        return dict(zip([c[0] for c in cur.description], cur.fetchone()))


@pytest.fixture
def audited(cms, model, monkeypatch):  # noqa: F811
    """Everything the agent would approve is large here, so its approvals wait for a person."""
    monkeypatch.setattr("agent.checks.HUMAN_OVER", 0)
    assert audit.run(cms.dir, 1.0) == 0
    return cms


def test_agreeing_releases_the_number_with_the_agents_evidence(audited, capsys):
    assert status(audited, "Wegovy", "2026-Q1") == ("held", "needs a person", "agent")
    read = types("x", "", "a", "")  # neither a wrong letter nor Enter decides anything; the last Enter takes the agent's cause
    assert human.run(audited.dir, "wegovy", read=read) == 0 and not read.left
    shown = capsys.readouterr().out
    assert "over $0 million" in shown and "changed whether or how the drug is covered" in shown and "price_change_pct" in shown
    assert status(audited, "Wegovy", "2026-Q1") == ("approved", None, "person")
    saved = latest(audited, "Wegovy")
    assert (saved["cause"], saved["official"], saved["agent_cause"]) == ("coverage_change", True, "coverage_change")
    assert len(json.loads(saved["evidence"])) == 2 and json.loads(saved["notices"])
    reason, = [r for r in handoff.build(audited.dir / "audit.duckdb")["reasons"] if r["drug"] == "Wegovy"]
    assert reason["certainty"] == "a person approved it" and len(reason["figures"]) == 2


def test_another_cause_leaves_the_agents_evidence_behind(audited):
    human.run(audited.dir, "Wegovy", read=types("a", "9", "2", "nothing", "zepbound"))  # there is no ninth cause, and no drug called nothing
    saved = latest(audited, "Wegovy")
    assert (saved["cause"], saved["other_drug"], saved["official"], saved["evidence"], saved["notices"]) == ("switched_drug", "Zepbound", False, "[]", "[]")
    h = handoff.build(audited.dir / "audit.duckdb")
    assert "No figures were recorded" in handoff.text(h)


def test_an_error_or_a_skip_stays_held(audited):
    before = status(audited, "Wegovy", "2026-Q1")
    human.run(audited.dir, "Wegovy", read=types("s"))
    human.run(audited.dir, "Wegovy", read=types("a"))  # the window closes before a cause is given
    assert status(audited, "Wegovy", "2026-Q1") == before
    human.run(audited.dir, "Wegovy", read=types("e", "7"))
    assert latest(audited, "Wegovy")["cause"] == "incomplete_drug"
    assert status(audited, "Wegovy", "2026-Q1") == ("held", "data error", "person")
    human.run(audited.dir, "Wegovy", read=types("a", ""))  # a second thought replaces the first
    assert status(audited, "Wegovy", "2026-Q1") == ("approved", None, "person")


def test_the_list_holds_only_what_waits(audited, capsys):
    human.run(audited.dir, only_list=True)
    shown = capsys.readouterr().out
    with duckdb.connect(str(audited.dir / "audit.duckdb"), read_only=True) as con:
        held = con.execute("select drug, quarter from number_status where state = 'IL' and held_because = 'needs a person'").fetchall()
        x = human.waiting(con, LAST)
    assert held and {(c["drug"], c["quarter"]) for c in x} == set(held) and all(f"{d}, {q}" in shown for d, q in held)
    assert "Ozempic" not in shown  # the agent is sure it is an error: held, and nothing to settle
    assert [c["quarter"] == LAST for c in x] == sorted((c["quarter"] == LAST for c in x), reverse=True)
    human.run(audited.dir, "Ozempic", read=types("a", "1"))  # but a person can overrule it
    assert status(audited, "Ozempic") == ("approved", None, "person")


def test_it_says_when_enough_is_approved(audited, monkeypatch, capsys):
    with duckdb.connect(str(audited.dir / "audit.duckdb"), read_only=True) as con:
        share = lambda: con.execute("select approved_share::double from dashboard_summary where level = 'state' and quarter = ?", [LAST]).fetchone()[0]
        before = share()
    monkeypatch.setattr(settings, "MIN_APPROVED", before + 1e-6)
    human.run(audited.dir, "Ozempic", read=types("a", "1"))
    shown = capsys.readouterr().out
    assert "more." in shown and "enough for the insight agent" in shown
    with duckdb.connect(str(audited.dir / "audit.duckdb"), read_only=True) as con:
        after = share()
    assert after > before and shown.count(f"{after:.1%}") >= 2  # the running figure and the final one agree


def test_a_decision_belongs_to_the_number_that_was_shown(audited):
    human.run(audited.dir, "Ozempic", read=types("a", "1"))
    scale(pick(audited.rows["sdud_2026"], "IL", "2", OZEMPIC), spend=1.1)  # CMS revises it
    audited.publish("sdud_2026")
    run(audited.dir, download=False)
    assert status(audited, "Ozempic") == ("held", "not reviewed", None)


def test_a_whole_quarter_cannot_be_approved(cms):  # noqa: F811
    for row in cms.rows["sdud_2026"]:
        if row[1] == "IL" and row[7] == "2":
            scale(row, volume=0.6)
    cms.publish("sdud_2026")
    run(cms.dir, download=False)
    with connect(cms.dir) as con:
        mark = audit.whole_quarters(con, "2026-Q1")[LAST]["fingerprint"]
        con.execute("""insert into ops.decisions by name select 'agent' as decided_by, 'IL' as state, ? as quarter, ? as fingerprint, 'unclear' as verdict,
            'no_explanation' as cause, 'the agent isn''t sure' as to_person, 'unclear' as agent_verdict, 'no_explanation' as agent_cause, 'x' as explanation,
            '[]' as evidence, '[]' as notices""", [LAST, mark])
    human.run(cms.dir, read=types("a", "e", "6"))
    with duckdb.connect(str(cms.dir / "audit.duckdb"), read_only=True) as con:
        x = audit.whole_quarters(con, "2026-Q1")[LAST]
        assert (x["verdict"], x["cause"], x["decided_by"]) == ("data error", "incomplete_state", "person")
        assert con.execute("select count(*) from number_status where state = 'IL' and quarter = ? and status = 'approved'", [LAST]).fetchone() == (0,)
        assert human.waiting(con, "2026-Q1", "Zepbound") == [c for c in human.waiting(con, "2026-Q1", "Zepbound") if c["quarter"] != LAST]


def test_a_reason_that_does_not_hold_is_never_the_default(cms, model, capsys):  # noqa: F811
    model.decide = staticmethod(lambda prompt: {**says(prompt), "verdict": "approve", "cause": "price_change", "notices": []} if "Wegovy" in prompt.split("\n")[1] else says(prompt))
    assert audit.run(cms.dir, 1.0) == 0
    with connect(cms.dir) as con:  # saved with another reason, as in the first audit
        con.execute("update ops.decisions set to_person = 'over $5 million, so a person approves it' where drug = 'Wegovy'")
    human.run(cms.dir, "Wegovy", read=types("a", ""))  # Enter picks nothing here
    assert "the agent's reason doesn't hold: the price hardly moved" in capsys.readouterr().out
    assert status(cms, "Wegovy", "2026-Q1") == ("held", "needs a person", "agent")
    human.run(cms.dir, "Wegovy", read=types("a", "", "5"))
    assert latest(cms, "Wegovy")["cause"] == "use_change" and latest(cms, "Wegovy")["evidence"] == "[]"


def for_the_owner(cause="coverage_change", value="0"):
    with_figures = [{"table": "T1", "row": LAST_WEGOVY, "column": c, "value": v, "shows": "the price stood still"} for c, v in (("price_change_pct", value), ("quarter", LAST_WEGOVY))]
    return [{"drug": "Wegovy", "quarter": LAST_WEGOVY, "verdict": "approve", "cause": cause, "explanation": "Coverage ended.", "evidence": with_figures}]


LAST_WEGOVY = "2026-Q1"


def test_a_decision_made_for_the_owner_says_so_and_can_be_changed(audited, capsys):
    before = status(audited, "Wegovy", "2026-Q1")
    with pytest.raises(ValueError, match="the value is"):  # a wrong figure saves nothing
        human.on_behalf(audited.dir, "Claude, asked by the owner", for_the_owner(value="12"))
    assert status(audited, "Wegovy", "2026-Q1") == before
    human.on_behalf(audited.dir, "Claude, asked by the owner", for_the_owner())
    assert status(audited, "Wegovy", "2026-Q1") == ("approved", None, "person")
    h = handoff.build(audited.dir / "audit.duckdb")
    reason, = [r for r in h["reasons"] if r["drug"] == "Wegovy"]
    assert reason["certainty"] == "likely" and "a person approved" not in handoff.text(h) and len(reason["figures"]) == 2
    human.run(audited.dir, "Wegovy", read=types("e", "7"))
    shown = capsys.readouterr().out
    assert "Claude, asked by the owner decided before: approve" in shown and "You decided before" not in shown
    assert {x["why"] for x in handoff.build(audited.dir / "audit.duckdb")["held"] if x["drug"] == "Wegovy"} == {"data error: part of one drug's data is missing or hidden"}


def test_an_error_called_for_the_owner_stays_likely(audited):
    human.on_behalf(audited.dir, "Claude, asked by the owner", [d | {"verdict": "data error"} for d in for_the_owner("incomplete_drug")])
    assert {x["why"] for x in handoff.build(audited.dir / "audit.duckdb")["held"] if x["drug"] == "Wegovy"} == {"likely data error: part of one drug's data is missing or hidden"}
