"""The agent's limits, tested offline: a stand-in answers instead of the model, so no test costs money."""
import json
import threading
from dataclasses import replace
from datetime import datetime

import anthropic
import duckdb
import httpx2
import pytest
from conftest import Cms
from test_flags import OZEMPIC, WEGOVY, ZEPBOUND, pick, scale

from agent import packet, settings
from agent.causes import CAUSES
from agent.checks import EXPLAINS, approval_problem
from agent.data import BadQuery, open_data, query
from agent.investigate import Budget, Job, Result, dollars, investigate, most, review, save, settle, tools
from pipeline import documents
from pipeline.run import run

WRONG = [{"drug": "Ozempic", "quarter": "2025-Q2"}]  # spending planted five times too high, but under $5 million
CUT = {"drug": "Zepbound", "quarter": "2025-Q3"}      # a price cut in every state
ENDED = {"drug": "Wegovy", "quarter": "2026-Q1"}      # use falls 95% in Illinois, and a notice says why


@pytest.fixture(scope="module")
def folder(tmp_path_factory):
    cms = Cms(tmp_path_factory.mktemp("secret-planted-copy"))
    scale(pick(cms.rows["sdud_2025"], "IL", "2", OZEMPIC), spend=5)
    for year, quarters in ((2025, "34"), (2026, "12")):
        for row in cms.rows[f"sdud_{year}"]:
            if row[2] == ZEPBOUND and row[7] in quarters:
                scale(row, spend=0.5)
        for row in cms.rows[f"nadac_{year}"]:
            if row[1] == ZEPBOUND and (int(row[3][:2]) + 2) // 3 in map(int, quarters):
                row[2] = str(float(row[2]) * 0.5)
    for q in "12":
        scale(pick(cms.rows["sdud_2026"], "IL", q, WEGOVY), volume=0.05)
    cms.publish()
    run(cms.dir, download=False)
    with duckdb.connect(str(cms.dir / "audit.duckdb")) as con:
        documents.create_tables(con)
        for title, text in (("Pharmacy update", "Wegovy is no longer covered for weight loss from January 1, 2026."),
                            ("Billing update", "Pharmacies must send every claim again by January 31, 2026.")):
            documents.save(con, cms.dir, {"state": "IL", "title": title, "url": f"https://illinois.gov/{title}", "body": b"<p>",
                                          "pages": [text], "published": datetime(2025, 12, 15).date()}, datetime.now())
        documents.match_flags(con)
    return cms.dir


@pytest.fixture(scope="module")
def con(folder):
    return open_data(folder / "audit.duckdb")


def use(name, **given):
    return {"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": given}


def finding(verdict="data error", cause="wrong_price", number="n1", evidence=None, **extra):
    good = [{"table": "T1", "row": "2025-Q2", "column": c, "value": v, "shows": "x"}
            for c, v in (("price_per_unit", "1600"), ("typical_price_change_pct", "0"))]
    return {"number": number, "verdict": verdict, "cause": cause, "other_drug": "", "explanation": "x", "notices": [],
            "evidence": good if evidence is None else evidence, **extra}


class Service:
    """Stands in for the model's service behind the real client library. Each reply is (stop reason, *content)."""

    def __init__(self, *replies, status=200):
        self.replies, self.status, self.asked = list(replies), status, []
        self.client = anthropic.Anthropic(api_key="test", max_retries=0, base_url="http://offline.test",
                                          http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(self.answer)))

    def answer(self, request):
        self.asked.append(json.loads(request.content))
        if self.status != 200:
            return httpx2.Response(self.status, json={"type": "error", "error": {"type": "x", "message": "x"}})
        stop, *content = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return httpx2.Response(200, json={
            "id": "msg", "type": "message", "role": "assistant", "model": settings.FIRST.id, "content": content, "stop_reason": stop,
            "stop_sequence": None, "usage": {"input_tokens": 1000, "output_tokens": 1000, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 1000}})


def ask(con, *replies, numbers=WRONG, budget=None, status=200, notices=True):
    service = Service(*replies, status=status)
    return investigate(service.client, con, "c07", numbers, budget or Budget(1), notices), service


def test_the_agent_cannot_reach_the_answers_or_change_anything(con, folder):
    names = {r[0] for r in query(con, "select table_name || '.' || column_name from information_schema.columns", 500)[1]}
    assert not any("rule" in n or "cause" in n for n in names)
    for sql in ("delete from drug_quarters", "create table x as select 1", "select 1; select 2", "attach 'x.db'", "set threads = 1",
                "select * from read_csv('/etc/hosts')", f"select * from '{folder}/audit.duckdb'", "select * from audit.main.flags",
                "copy drug_quarters to 'x.csv'", "nonsense"):
        with pytest.raises(BadQuery):
            query(con, sql)


def test_a_supported_finding_is_recorded(con):
    result, service = ask(con, ("tool_use", {"type": "thinking", "thinking": "", "signature": "s"}, use("run_sql", sql="select 'a' as k, 1 as n -- note", why="w")),
                          ("tool_use", use("submit_findings", findings=[finding(evidence=[
                              *finding()["evidence"], {"table": "S1", "row": "a", "column": "n", "value": "1", "shows": "x"}])])))
    answer, = result.answers
    assert (answer["verdict"], answer["cause"], answer["to_person"], result.stopped) == ("data error", "wrong_price", None, None)
    assert [any(str(r[0]) for r in query(con, e["sql"])[1]) for e in answer["evidence"]] == [True] * 3
    assert result.calls == 2 and result.cost == pytest.approx(2 * (1000 * (0.10 + 0.125 + 0.01 + 0.50)) / 1e6)
    first, second = service.asked
    assert second["messages"][:1] == first["messages"]  # history is only ever added to
    assert second["messages"][1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "s"}
    assert (first["model"], first["output_config"], first["max_tokens"]) == (settings.FIRST.id, {"effort": "medium"}, settings.FIRST.max_tokens)
    assert first["system"][0]["cache_control"] and all(t["strict"] for t in first["tools"])


def test_nothing_sent_gives_the_test_away(con, folder):
    _, service = ask(con, ("tool_use", use("read_notice", doc_id="none")), ("tool_use", use("submit_findings", findings=[finding()])))
    sent = json.dumps(service.asked).lower()
    assert not any(word in sent for word in (folder.name, "planted", "test case", "rule_cause", "c07"))


def test_without_notices_there_are_none(folder):
    con = open_data(folder / "audit.duckdb", notices=False)
    _, service = ask(con, ("tool_use", use("submit_findings", findings=[finding()])), numbers=[ENDED], notices=False)
    assert "notice" not in json.dumps(service.asked[0]).lower()
    assert [t["name"] for t in tools(False)] == ["run_sql", "submit_findings"]


def test_evidence_that_does_not_match_is_never_used(con):
    cell, other = finding()["evidence"]
    for bad in ([cell | {"value": "320"}, other], [cell | {"table": "T99"}, other], [cell | {"row": "2031-Q1"}, other],
                [cell | {"column": "x"}, other], [cell], [cell, cell], []):
        result, service = ask(con, ("tool_use", use("submit_findings", findings=[finding(evidence=bad)])))
        assert result.answers == [] and "didn't hold up" in result.stopped and result.calls == 2, bad
        assert service.asked[1]["messages"][-1]["content"][0]["is_error"]  # it was told, and had one more try
        assert service.asked[1]["messages"][1]["content"] == [use("submit_findings", findings=[finding(evidence=bad)])]  # sent back unchanged
    _, service = ask(con, ("tool_use", use("submit_findings", findings=[finding(cause="price_change", evidence=[])])))
    told = service.asked[1]["messages"][-1]["content"][0]["content"]
    assert "doesn't belong" in told and "two different figures" in told  # every problem at once
    blank = {"table": "T1", "row": "2024-Q1", "column": "spend_change_pct", "value": "", "shows": "x"}
    assert ask(con, ("tool_use", use("submit_findings", findings=[finding(evidence=[cell, blank])])))[0].answers
    result, _ = ask(con, ("tool_use", use("submit_findings", findings=[finding(evidence=[])])), ("tool_use", use("submit_findings", findings=[finding()])))
    assert result.answers and result.calls == 2
    for bad in ([finding(cause="price_change")], [finding(number="n2")], [finding(), finding()],
                [finding(notices=[{"doc_id": "none", "quote": "words that are long enough"}])]):
        assert ask(con, ("tool_use", use("submit_findings", findings=bad)))[0].answers == []


def test_whatever_goes_wrong_the_number_stays_held(con):
    said = use("submit_findings", findings=[finding("approve", "price_change")])
    for stop in ("max_tokens", "refusal", "schema_enforcement_failed", "model_context_window_exceeded"):
        result, _ = ask(con, (stop, said))
        assert result.answers == [] and stop in result.stopped and result.calls == 1
    result, service = ask(con, ("end_turn", {"type": "text", "text": "Approve it."}))
    assert result.answers == [] and result.calls == 2  # one reminder, then a person
    assert ask(con, ("end_turn",))[0].answers == []  # a reply with nothing in it
    result, _ = ask(con, ("tool_use", use("run_sql", sql="select 1 as a", why="again")))
    assert result.answers == [] and result.calls == settings.FIRST.max_calls
    assert "unavailable" in ask(con, ("end_turn",), status=529)[0].stopped
    with pytest.raises(anthropic.AuthenticationError):  # a bad key stops the run
        ask(con, ("end_turn",), status=401)


def test_spending_never_passes_the_limits(con):
    again = ("tool_use", use("run_sql", sql="select 1 as a", why="again"))
    one = most(settings.FIRST, 20_000)  # more than a first prompt can have here
    result, service = ask(con, again, budget=Budget(one * 0.5))
    assert (result.calls, service.asked, result.stopped) == (0, [], "the run reached its spending limit")
    budget = Budget(one * 1.2)
    result, _ = ask(con, again, budget=budget)
    assert budget.spent <= budget.limit and budget.held == pytest.approx(0) and 0 < result.calls < settings.FIRST.max_calls
    small = replace(settings.FIRST, case_limit=one * 1.2)
    result = investigate(Service(again).client, con, "c07", WRONG, Budget(1), True, small)
    assert result.stopped == "the case reached its spending limit" and 0 < result.cost <= small.case_limit
    huge, service = ask(con, ("tool_use", use("run_sql", sql="select repeat('x', 1000000) as a", why="w")), ("end_turn",))
    assert len(service.asked) == 3 and len(json.dumps(service.asked[1]["messages"][-1])) < 2 * settings.MAX_RESULT


def approve(con, number, cause, **extra):
    n = packet.Number("n1", number["drug"], number["quarter"])
    return approval_problem(con, n, finding("approve", cause, **extra))


def test_an_approval_must_fit_its_cause(con):
    assert approve(con, CUT, "price_change") is None
    for cause in set(CAUSES["approve"]) - {"price_change"}:
        assert approve(con, CUT, cause, other_drug="Wegovy"), cause
    for cause in CAUSES["approve"]:  # no reason releases a wrong price
        assert approve(con, WRONG[0], cause, other_drug="Wegovy"), cause
        assert approve(con, {"drug": None, "quarter": "2025-Q2"}, cause), cause
    notices = {title: doc for doc, title in con.execute("select doc_id, title from notices").fetchall()}
    cite = lambda title: [{"doc_id": notices[title], "quote": "x"}]
    assert approve(con, ENDED, "coverage_change", notices=cite("Pharmacy update")) is None
    assert "names the drug" in approve(con, ENDED, "coverage_change", notices=cite("Billing update"))
    assert "names the drug" in approve(con, ENDED, "coverage_change")


def test_a_cause_that_hardly_moved_explains_nothing(folder):
    con = open_data(folder / "audit.duckdb")
    con.execute("update drug_quarters set price_change_pct = 3, prescriptions_change_pct = 3 where drug = 'Zepbound' and quarter = '2025-Q3'")
    for cause in ("price_change", "use_change", "switched_drug"):  # even though every state shows the same
        assert "hardly moved" in approve(con, CUT, cause, other_drug="Wegovy")


def test_a_doubtful_approval_goes_to_a_person_with_the_agents_answer_kept(con, tmp_path):
    result, _ = ask(con, ("tool_use", use("submit_findings", findings=[finding("approve", "price_change")])))
    answer, = result.answers
    assert (answer["verdict"], answer["cause"]) == ("unclear", "no_explanation") and "other states" in answer["to_person"]
    assert (answer["agent_verdict"], answer["agent_cause"]) == ("approve", "price_change")
    save(result, tmp_path, "c07")
    assert json.loads((tmp_path / "c07.json").read_text())["answers"] == [answer]


def test_a_switch_must_look_like_patients_moving(folder):
    """The brand loses 800 prescriptions. What the other drug and the missing rows show decides the rest."""
    def outcome(gained=300_000, other_type="Asthma", row_gone=False, states_now=40, cause="switched_drug", other_before="shown"):
        con = open_data(folder / "audit.duckdb")
        for drug, kind, quarter, rx, spend, change in (
                ("Brand", "Asthma", "2025-Q1", 1000, 1e6, 0), ("Brand", "Asthma", "2025-Q2", 200, 2e5, -80),
                ("Generic", other_type, "2025-Q1", 100, 5e4, 0), ("Generic", other_type, "2025-Q2", 900, 5e4 + gained, 800)):
            con.execute("insert into drug_quarters by name select 'IL' as state, ? as drug, ? as drug_type, ? as quarter, ? as prescriptions, ? as spend, "
                        "? as prescriptions_change_pct", [drug, kind, quarter, rx, spend, change])
        if other_before == "hidden":
            con.execute("update drug_quarters set spend = null, prescriptions = null where drug = 'Generic' and quarter = '2025-Q1'")
        if other_before == "no row":
            con.execute("delete from drug_quarters where drug = 'Generic' and quarter = '2025-Q1'")
        for quarter, payment, spend in (("2025-Q1", "managed care", 8e5), ("2025-Q1", "fee-for-service", 2e5),
                                        ("2025-Q2", "managed care", 1e5), ("2025-Q2", "fee-for-service", 1e5)):
            if not (row_gone and (quarter, payment) == ("2025-Q2", "managed care")):
                con.execute("insert into illinois_rows by name select 'Brand' as drug, 'b' as drug_code, ? as quarter, ? as payment_type, ? as spend, "
                            "'reported' as status, 'current' as file_version", [quarter, payment, spend])
        con.execute("insert into code_states by name select 'b' as drug_code, unnest(['2025-Q1', '2025-Q2']) as quarter, unnest([40, ?]) as states_reporting", [states_now])
        return approve(con, {"drug": "Brand", "quarter": "2025-Q2"}, cause, other_drug="Generic")

    assert outcome() is None
    assert outcome(other_before="no row") is None  # a generic that has just been launched
    assert "hidden" in outcome(other_before="hidden")  # it may only have become visible
    assert "filing mistake" in outcome(gained=800_000)
    assert "same thing" in outcome(other_type="Migraine")
    for cause in CAUSES["approve"]:  # part of the data is missing, whatever the agent calls it
        assert "most states still report" in outcome(row_gone=True, cause=cause)
    assert outcome(row_gone=True, states_now=3) is None  # the product was withdrawn everywhere


class Two:
    """Stands in for both models. Each gives the same finding every time: (verdict, cause)."""

    def __init__(self, first, second):
        self.says, self.asked = {settings.FIRST.id: first, settings.SECOND.id: second}, []
        self.client = anthropic.Anthropic(api_key="test", max_retries=0, base_url="http://offline.test",
                                          http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(self.answer)))

    def answer(self, request):
        body = json.loads(request.content)
        self.asked.append(body)
        said = self.says[body["model"]]
        if said is None:
            return httpx2.Response(200, json=reply(body["model"], "refusal"))
        return httpx2.Response(200, json=reply(body["model"], "tool_use", use("submit_findings", findings=[finding(*said)])))

    def second(self):
        return [b for b in self.asked if b["model"] == settings.SECOND.id]


def reply(model, stop, *content):
    return {"id": "msg", "type": "message", "role": "assistant", "model": model, "content": content, "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 1000, "output_tokens": 1000}}


def cascade(con, tmp_path, first, second, rule, cases=1, numbers=WRONG):
    model, settled = Two(first, second), {}
    jobs = [Job(f"c{i:02d}", con, f"c{i:02d}", numbers, [rule] * len(numbers)) for i in range(cases)]
    error = review(model.client, jobs, Budget(5), True, tmp_path, lambda job, r: settled.__setitem__(job.name, r))
    assert error is None and len(settled) == cases
    return model, [settled[j.name].answers[0] for j in jobs]


WRONG_PRICE, WRONG_UNITS, SWITCH = ("data error", "wrong_price"), ("data error", "wrong_units"), ("approve", "switched_drug")


def test_only_disputed_answers_get_a_second_look(con, tmp_path):
    for first, rule, looks in ((WRONG_PRICE, WRONG_PRICE, 0), (WRONG_PRICE, WRONG_UNITS, 1), (WRONG_PRICE, ("approve", "use_change"), 1),
                               (WRONG_PRICE, ("unclear", "no_explanation"), 0),              # the rules name no cause
                               (("unclear", "no_explanation"), WRONG_PRICE, 0),              # doubtful: straight to a person
                               (("approve", "price_change"), WRONG_PRICE, 0),                # code refused the approval: the same
                               (("data error", "duplicate_rows"), ("data error", "impossible_values"), 0)):  # one SQL check covers both
        model, (answer,) = cascade(con, tmp_path, first, WRONG_UNITS, rule)
        assert len(model.second()) == looks and answer["moved_up"] == bool(looks), (first, rule)
        assert answer["model"] == (settings.SECOND.id if looks else settings.FIRST.id)
    # The second model gets the same case, and nothing about what the first one or the rules said
    model, (answer,) = cascade(con, tmp_path, WRONG_PRICE, WRONG_UNITS, SWITCH)
    first, second = model.asked
    assert second["messages"] == first["messages"] and (answer["cause"], answer["first_cause"]) == ("wrong_units", "wrong_price")


def test_the_largest_disputes_go_first_and_the_rest_to_a_person(con, tmp_path, monkeypatch):
    model, answers = cascade(con, tmp_path, WRONG_PRICE, WRONG_PRICE, WRONG_UNITS, cases=settings.MAX_SECOND + 2)
    assert len(model.second()) == settings.MAX_SECOND
    assert [a["verdict"] for a in answers] == ["data error"] * settings.MAX_SECOND + ["unclear"] * 2
    assert "second look" in answers[-1]["to_person"] and answers[-1]["agent_verdict"] == "data error"
    with monkeypatch.context() as m:  # the first two cases are now the smallest
        m.setattr("agent.investigate.dollars", lambda job: int(job.name[1:]))
        _, answers = cascade(con, tmp_path, WRONG_PRICE, WRONG_PRICE, WRONG_UNITS, cases=settings.MAX_SECOND + 2)
    assert [a["moved_up"] for a in answers] == [False] * 2 + [True] * settings.MAX_SECOND
    small, large = [{"drug": "Zepbound", "quarter": "2025-Q2"}], WRONG
    jobs = [Job(name, con, name, n, [WRONG_UNITS]) for name, n in (("a", small), ("b", large), ("c", [{"drug": None, "quarter": "2025-Q2"}]))]
    assert dollars(jobs[0]) < dollars(jobs[1]) < dollars(jobs[2])


def test_the_second_look_cannot_release_a_number_alone(con, tmp_path, monkeypatch):
    monkeypatch.setattr("agent.investigate.approval_problem", lambda *_: None)  # as if code had no objection
    _, (answer,) = cascade(con, tmp_path, WRONG_PRICE, SWITCH, WRONG_UNITS)
    assert answer["verdict"] == "unclear" and "only the second look" in answer["to_person"]
    _, (answer,) = cascade(con, tmp_path, WRONG_PRICE, SWITCH, ("approve", "use_change"))
    assert answer["verdict"] == "approve"  # the rules said so too
    _, (answer,) = cascade(con, tmp_path, SWITCH, None, WRONG_UNITS)
    assert answer["verdict"] == "unclear" and "no answer" in answer["to_person"]  # the first answer doesn't stand
    _, (answer,) = cascade(con, tmp_path, SWITCH, WRONG_UNITS, WRONG_UNITS)
    assert (answer["verdict"], answer["cause"]) == WRONG_UNITS


def test_a_second_look_covers_the_whole_case():
    said = lambda verdict, cause, person=None: {"verdict": verdict, "cause": cause, "to_person": person, "model": "first", "moved_up": False}
    job = Job("a", None, "a", [{}] * 3, [("data error", "incomplete_drug"), ("data error", "wrong_price"), ("data error", "wrong_price")])
    first = Result("a", [said("data error", "incomplete_drug"), said("data error", "wrong_drug"), said("unclear", "no_explanation", "not sure")], None, cost=1, calls=1)
    second = Result("a", [said("data error", "wrong_drug")] * 3, None, cost=2, calls=2)
    out = settle(job, first, second)
    assert [(x["cause"], x["moved_up"]) for x in out.answers] == [("wrong_drug", True)] * 2 + [("no_explanation", False)]  # doubtful: still a person
    assert (out.cost, out.calls) == (3, 3)
    out = settle(job, first, Result("a", [], "refusal"))
    assert [x["to_person"] is None for x in out.answers] == [True, False, False] and out.answers[0]["cause"] == "incomplete_drug"


def test_a_large_number_still_shows_what_is_wrong_with_its_cause(con, monkeypatch):
    monkeypatch.setattr("agent.checks.HUMAN_OVER", 0)
    assert "a person approves it" in approve(con, CUT, "price_change")  # everything else holds
    assert "drug list" in approve(con, CUT, "coverage_change")


def test_a_new_drug_must_be_new_and_growing_everywhere(folder):
    def outcome(new=True, before=40, hidden=0, others=8, others_before=20, cost=1000, check="spend_from_nothing"):
        con = open_data(folder / "audit.duckdb")
        for state in ["IL", *(f"S{i}" for i in range(others))]:
            mine = state == "IL"
            for quarter, rx in (("2025-Q1", before if mine else others_before), ("2025-Q2", 90 if mine else 50)):
                con.execute("""insert into drug_quarters by name select ? as state, 'Newone' as drug, ? as quarter, ? as prescriptions, ? as spend, ? as cost_per_prescription,
                    ? as hidden_rows, '2025-Q1' as first_reported, ? as is_new""", [state, quarter, rx, 1e5, cost if mine else 1000, hidden, new])
        con.execute("insert into checks by name select 'Newone' as drug, '2025-Q2' as quarter, ? as check_name", [check])
        return approve(con, {"drug": "Newone", "quarter": "2025-Q2"}, "new_drug")

    assert outcome() is None and outcome(before=None, hidden=1) is None
    assert "isn't new" in outcome(new=False)
    assert "didn't grow" in outcome(before=90) and "didn't grow" in outcome(before=None, hidden=9)  # 9 hidden rows can hold 90
    assert "five other states" in outcome(others=4) and "five other states" in outcome(others_before=50)
    assert "cost" in outcome(cost=1300) and "cost" in outcome(cost=700)
    assert "price vs nadac" in outcome(check="price_vs_nadac")


def test_an_approval_must_explain_every_check(folder):
    """Vyjuvek's pattern: more patients explain more spending, but not more units for each of them."""
    assert set(EXPLAINS) == set(CAUSES["approve"])
    con = open_data(folder / "audit.duckdb")
    flag = lambda check: con.execute("insert into checks by name select 'Zepbound' as drug, '2025-Q3' as quarter, ? as check_name", [check])
    flag("spend_change")
    assert approve(con, CUT, "price_change") is None
    for check in ("units_per_prescription", "hidden_rows"):
        flag(check)
        assert check.replace("_", " ") in approve(con, CUT, "price_change")
        con.execute("delete from checks where check_name = ? and drug = 'Zepbound'", [check])
    assert approve(con, CUT, "price_change") is None


def test_bad_evidence_on_one_number_does_not_hold_back_the_others(con):
    good, bad = finding(), finding(number="n2", evidence=[])
    result, service = ask(con, ("tool_use", use("submit_findings", findings=[good, bad])), numbers=[WRONG[0], CUT])
    one, two = result.answers
    assert (one["verdict"], one["cause"], one["to_person"]) == ("data error", "wrong_price", None) and result.calls == 2
    assert (two["verdict"], two["agent_verdict"]) == ("unclear", "unclear") and "didn't hold up" in two["to_person"]


def test_the_first_saved_drug_list_is_not_shown_as_a_change(folder):
    con = open_data(folder / "audit.duckdb")
    con.execute("""insert into drug_list by name select 'Wegovy' as drug, unnest(['SOLN', 'TAB']) as form, 'preferred' as status,
        unnest([date '2026-01-01', date '2025-03-13']) as first_listed, date '2026-10-20' as last_listed, unnest([false, true]) as since_first_saved_list""")
    case = packet.Case("c", [])
    packet.drug_list(con, case, "Wegovy", ())
    table, = case.tables.values()
    assert [r[table.columns.index("first_listed")] for r in table.rows] == ["already on the first saved list, 2025-03-13", "2026-01-01"]


def test_a_call_waits_for_the_others_before_it_gives_up():
    def ask_for(budget, most):
        got = []
        thread = threading.Thread(target=lambda: got.append(budget.reserve(most)), daemon=True)
        thread.start()
        thread.join(0.3)
        return got, thread

    budget = Budget(1.0)
    assert budget.reserve(0.6)
    got, thread = ask_for(budget, 0.6)
    assert got == []                 # it doesn't fit now, but may when the first call turns out cheap
    budget.settle(0.6, 0.1)
    thread.join(5)
    assert got == [True] and budget.spent + budget.held <= budget.limit
    assert ask_for(budget, 0.95)[0] == [False]  # it can never fit
    got, thread = ask_for(budget, 0.8)
    budget.settle(0.6, 0.3)          # the second call was dear, so now it can't fit
    thread.join(5)
    assert got == [False]
    assert budget.reserve(0.5)
    got, thread = ask_for(budget, 0.5)
    budget.stop()                    # an error ends the run: nobody is left waiting
    thread.join(5)
    assert got == [False]
