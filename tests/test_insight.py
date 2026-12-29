"""The stories: every figure is the database's, nothing held gets out, and a claim the data doesn't support never reaches the page.

A stand-in answers instead of the model, so no test costs money.
"""
import copy
import json
import re
import sys

import anthropic
import duckdb
import httpx2
import pytest
from test_agent import use
from test_handoff import LAST, cms, made, person, says, status  # noqa: F401

from agent import handoff, insight, settings
from agent import run as audit
from agent.figures import ILLINOIS, STATES, Figure, fill
from agent.investigate import Budget
from evaluation.build import copy_data
from pipeline.load import connect
from pipeline.run import run
from report import build as report

HELD = ("7654321", "7654.3", "7.654", "7.7 million", "4321098", "4321.1", "4.321", "4.3 million")


def cell(prompt, title, row, column):
    """A pointer to a cell, read from the prompt the way the model has to."""
    number, body = re.search(rf"## (T\d+)\. {title}[^\n]*\n(.*?)(?:\n\n|\Z)", prompt, re.S).groups()
    head, *lines = [line.split(" | ") for line in body.split("\n")]
    return {"table": number, "row": row, "column": column, "value": next(x for x in lines if x[0] == row)[head.index(column)]}


def tells(prompt):
    """What the stand-in writes: one story about a reviewed cause and one about a change nobody reviewed."""
    big = lambda drug, column: cell(prompt, "The largest approved changes", drug, column)
    figures = lambda *cells: [{"id": f"f{i}", **c} for i, c in enumerate(cells, 1)]
    cause = re.search(r"- (c\d+): Wegovy, 2026-Q1", prompt)[1]
    return [
        {"title": "Wegovy fell when its coverage ended", "drugs": ["Wegovy"], "reviewed_causes": [cause],
         "what_changed": "Spending on Wegovy was {f1} from a year earlier, and prescriptions were {f2}.",
         "why": "Coverage for weight loss ended in January. The price was {f3}, so patients left.",
         "comparison": "The typical state's spending was {f4}.", "next_step": "Watch whether use settles in the next quarter.",
         "figures": figures(*(big("Wegovy", c) for c in ("spend_change_pct", "prescriptions_change_pct", "price_change_pct", "typical_spend_change_pct")))},
        {"title": "Zepbound costs less everywhere", "drugs": ["Zepbound"], "reviewed_causes": [],
         "what_changed": "Spending on Zepbound fell {f1} from a year earlier, to {f2}.", "why": "The price was {f3}, which suggests a price cut.",
         "comparison": "The price was {f4} in the typical state too.", "next_step": "Check the price in the next file.",
         "figures": figures(big("Zepbound", "spend_change_pct"), cell(prompt, "Zepbound in Illinois, every quarter", LAST, "spend_millions"),
                            big("Zepbound", "price_change_pct"), big("Zepbound", "typical_price_change_pct"))}]


@pytest.fixture
def writer(monkeypatch):
    """Replaces the paid service for both agents. writer.sent holds what the insight agent was sent, call by call."""
    class Writer:
        sent, looked, status, tell, seen = [], [], 200, staticmethod(lambda prompt, turn: tells(prompt) if turn == 0 else []), []

    def answer(request):
        body = json.loads(request.content)
        first = body["messages"][0]["content"]
        Writer.seen.append(body)
        if body["tools"][-1]["name"] == "submit_stories":
            Writer.sent.append(body)
            if Writer.status != 200:
                return httpx2.Response(Writer.status, json={"type": "error", "error": {"type": "x", "message": "x"}})
            said = Writer.tell(first, len(body["messages"]) // 2)
            content, stop = ([use("submit_stories", stories=said)], "tool_use") if said is not None else ([], "max_tokens")
        elif body["tools"][-1]["name"] == "submit_facts":
            Writer.looked.append(first)
            if Writer.status != 200:
                return httpx2.Response(Writer.status, json={"type": "error", "error": {"type": "x", "message": "x"}})
            content, stop = [use("submit_facts", facts=[])], "tool_use"
        else:
            content, stop = [use("submit_findings", findings=[{"number": "n1", "other_drug": "", "explanation": "x", **says(first)}])], "tool_use"
        return httpx2.Response(200, json={"id": "m", "type": "message", "role": "assistant", "model": body["model"], "stop_reason": stop, "stop_sequence": None,
                                          "content": content, "usage": {"input_tokens": 1000, "output_tokens": 100}})

    Writer.sent, Writer.looked, Writer.seen = [], [], []
    client = anthropic.Anthropic(api_key="test", max_retries=0, base_url="http://offline.test",
                                 http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(answer)))
    monkeypatch.setattr(anthropic, "Anthropic", lambda **_: client)
    return Writer


@pytest.fixture
def audited(cms, writer):  # noqa: F811
    assert audit.run(cms.dir, 1.0) == 0
    return cms


def on_page(cms):  # noqa: F811
    return report.page_data(cms.dir)["insight"]


def test_stories_carry_the_databases_figures_and_nothing_held(audited, writer):
    assert on_page(audited)["written"] is None and on_page(audited)["stories"] == []
    assert insight.run(audited.dir, 0.05) == 0 and len(writer.sent) == 1
    assert writer.sent[0]["model"] == settings.WRITER.id and writer.sent[0]["max_tokens"] == settings.WRITER.max_tokens
    page = on_page(audited)
    wegovy, zepbound = page["stories"]
    with duckdb.connect(str(audited.dir / "audit.duckdb"), read_only=True) as con:
        change, = con.execute("select spend_change_yoy_pct from metrics_state_drug_quarter where state = 'IL' and drug = 'Wegovy' and quarter = ?", [LAST]).fetchone()
        spend, = con.execute("select spend::double from metrics_state_drug_quarter where state = 'IL' and drug = 'Zepbound' and quarter = ?", [LAST]).fetchone()
    assert f"Spending on Wegovy was down {abs(100 * change):.0f}% from a year earlier" in wegovy["what_changed"]
    assert zepbound["figures"][1]["text"] == zepbound["what_changed"].split(", to ")[1].rstrip(".") == (f"${spend / 1e6:.1f} million" if spend >= 999.5e3 else f"${round(spend, -3):,.0f}")
    assert "{" not in json.dumps([[s[p] for p in insight.PARTS] for s in page["stories"]])
    # How sure it may sound comes from the review, not from the model
    assert (wegovy["label"], zepbound["label"]) == ("confirmed", "possible")
    assert wegovy["sources"][0]["url"] == "https://illinois.gov/a" and wegovy["causes"] and not zepbound["causes"]
    assert zepbound["in_review"] == [{"drug": "Zepbound", "quarters": ["Q4 2025", "Q1 2026"]}] and wegovy["in_review"] == []
    for out in (json.dumps(writer.sent), json.dumps(page, default=str)):
        assert not [v for v in HELD if v in out.replace(",", "")]


def test_the_same_data_is_never_paid_for_twice(audited, writer):
    insight.run(audited.dir, 0.05)  # no money for the web, so it waits, and the stories aren't paid for again because of that
    assert insight.run(audited.dir, 0.05) == 0 and len(writer.sent) == 1 and not writer.looked
    assert insight.run(audited.dir, 0.4) == 0 and len(writer.sent) == 1 and len(writer.looked) == 2  # the web had nothing
    assert insight.run(audited.dir, 0.4) == 0 and len(writer.looked) == 2
    run(audited.dir, download=False)  # a pipeline run on the same files: the audit has to finish again before new stories
    with pytest.raises(handoff.NotReady):
        handoff.build(audited.dir / "audit.duckdb")
    assert len(on_page(audited)["stories"]) == 2  # but the old ones still hold, so they stay on the page
    assert audit.run(audited.dir, 1.0) == 0 and insight.run(audited.dir, 0.05) == 0 and len(writer.sent) == 1
    assert insight.run(audited.dir, 0.05, again=True) == 0 and len(writer.sent) == 2


def test_a_story_leaves_the_page_when_its_numbers_do(audited, writer):
    insight.run(audited.dir, 0.05)
    person(audited, "Wegovy", "2026-Q1", "data error", "incomplete_drug")  # a person overrules the cause the story rests on
    page = on_page(audited)
    assert [s["title"] for s in page["stories"]] == ["Zepbound costs less everywhere"] and page["outdated"] == 1
    calls = len(writer.seen)
    report.refresh(audited.dir)
    assert len(writer.seen) == calls  # making a page never asks a model


def test_two_corrections_then_only_the_bad_story_is_dropped(audited, writer):
    def tell(prompt, turn):
        good, bad = tells(prompt)
        bad["what_changed"] = "Spending on Zepbound rose {f1} from a year earlier, to {f2}."
        return [good, bad] if turn == 0 else [bad]
    writer.tell = staticmethod(tell)
    assert insight.run(audited.dir, 0.05) == 0 and len(writer.sent) == 3
    told = writer.sent[1]["messages"][-1]["content"][0]["content"]
    assert "Recorded: 'Wegovy fell when its coverage ended'" in told and "but the text says 'rose'" in told
    assert [s["title"] for s in on_page(audited)["stories"]] == ["Wegovy fell when its coverage ended"]


def test_no_answer_is_not_saved_as_one(audited, writer):
    writer.status = 500
    assert insight.run(audited.dir, 0.05) == 1
    writer.status, writer.tell = 200, staticmethod(lambda prompt, turn: None)  # cut off before it handed anything in
    assert insight.run(audited.dir, 0.05) == 1
    assert insight.run(audited.dir, 0.0001) == 1 and len(writer.sent) == 2  # no money for even one call, so none is made
    assert on_page(audited)["written"] is None
    writer.tell = staticmethod(lambda prompt, turn: tells(prompt))
    assert insight.run(audited.dir, 0.05) == 0 and len(on_page(audited)["stories"]) == 2


def test_the_audit_command_writes_the_stories_with_what_is_left(cms, writer, monkeypatch):  # noqa: F811
    limits = []
    real = insight.run
    monkeypatch.setattr(insight, "run", lambda d, limit: limits.append(limit) or real(d, limit))
    monkeypatch.setattr(sys, "argv", ["run", "--data-dir", str(cms.dir), "--dry-run"])
    assert audit.main() == 0 and not writer.seen
    monkeypatch.setattr(sys, "argv", ["run", "--data-dir", str(cms.dir), "--limit", "0.9"])
    assert audit.main() == 0
    with duckdb.connect(str(cms.dir / "audit.duckdb"), read_only=True) as con:
        spent, = con.execute("select cost_usd from ops.audits order by started_at desc limit 1").fetchone()
    assert limits == [pytest.approx(0.9 - spent)] and spent > 0
    page = json.loads(re.search(r'id="data">(.*?)</script>', (cms.dir / "reports" / "latest.html").read_text(), re.S)[1])
    assert len(page["insight"]["stories"]) == 2


def test_a_test_copy_starts_without_stories(audited, writer, tmp_path_factory):
    insight.run(audited.dir, 0.05)
    target = tmp_path_factory.mktemp("copy") / "a"
    copy_data(audited.dir, target)
    with connect(target) as con:
        assert con.execute("select count(*) from ops.stories").fetchone() == (0,)


BAD = {  # what is wrong with the story: the change to it, and what the model is told
    "typed number": (dict(why="The price was {f3}, or 49%, which suggests a price cut."), "types a number"),
    "amount in words": (dict(why="The price halved, {f3}, which suggests a price cut."), "amount in words"),
    "wrong direction": (dict(what_changed="Spending on Zepbound rose {f1} from a year earlier, to {f2}."), "but the text says 'rose'"),
    "too sure": (dict(why="The price was {f3}, so this may be a cut, and it is likely one."), "it is only possible"),
    "no hedge": (dict(why="The price was {f3}, because of a price cut."), "must say may"),
    "outside fact": (dict(why="The price was {f3}, which suggests the maker raised its rebates."), "outside the tables"),
    "unknown name": (dict(why="The price was {f3}, which may push patients to Saxenda."), "names something the tables don't"),
    "no other states": (dict(comparison="In Illinois the price was {f3}."), "a figure about other states"),
    "whose figure it is": (dict(comparison="In Illinois the price was {f3}, and later {f4}."), "is about the typical state, but"),
    "whole state": (dict(title="Total spending rose with Zepbound"), "isn't settled"),
    "how it was checked": (dict(comparison="No one has reviewed it. The price was {f4} in the typical state."), "how the numbers were checked"),
    "table name": (dict(comparison="In T2 the price was {f4} in the typical state."), "can't see"),
    "advice": (dict(next_step="Cover Zepbound again."), "next_step must start with"),
    "no figure": (dict(comparison="Prices fell in other states too."), "comparison needs at least one figure"),
    "a cause that isn't there": (dict(reviewed_causes=["c99"]), "no reviewed cause c99"),
    "held drug": (dict(drugs=["Zepbound", "Ozempic"]), "held back"),
    "one state for all": (dict(comparison="The price was {f4} in the typical state. Illinois fell further than other states."), "speaks for every state"),
    "nobody else": (dict(comparison="Other states did not see it. The price was {f4} in the typical state."), "speaks for every state"),
    "states without a count": (dict(comparison="Most states saw it. The price was {f4} in the typical state."), "needs a figure about other states"),
}


@pytest.fixture(scope="module")
def ready(made, tmp_path_factory):  # noqa: F811
    """What the insight agent is given, and a good story, once for all the checks below."""
    monkey = pytest.MonkeyPatch()
    target = tmp_path_factory.mktemp("ready") / "a"
    import shutil
    shutil.copytree(made.dir, target)
    def answer(request):
        body = json.loads(request.content)
        found = [{"number": "n1", "other_drug": "", "explanation": "x", **says(body["messages"][0]["content"])}]
        return httpx2.Response(200, json={"id": "m", "type": "message", "role": "assistant", "model": "m", "stop_reason": "tool_use", "stop_sequence": None,
                                          "content": [use("submit_findings", findings=found)], "usage": {"input_tokens": 1, "output_tokens": 1}})
    client = anthropic.Anthropic(api_key="test", base_url="http://offline.test", http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(answer)))
    monkey.setattr(anthropic, "Anthropic", lambda **_: client)
    assert audit.run(target, 1.0) == 0
    monkey.undo()
    h = handoff.build(target / "audit.duckdb")
    h["total"] |= {"last_quarter_direction_is_clear": True, "last_year_direction_is_clear": False}
    return h, tells(handoff.text(h))


@pytest.mark.parametrize("name", BAD)
def test_a_story_the_data_does_not_support_is_refused(ready, name):
    h, (_, good) = ready
    assert insight.problems_of(h, good) == []
    change, told = BAD[name]
    wrong = insight.problems_of(h, copy.deepcopy(good) | change)
    assert told in " ".join(wrong), wrong


def test_a_figure_must_be_a_cell_that_shows_a_value(ready):
    h, (_, good) = ready
    for change, told in (({"value": "12.3"}, "the value is"), ({"row": "Nosuch"}, "no row"), ({"column": "nosuch"}, "no column"), ({"table": "T99"}, "no table"),
                         ({"table": good["figures"][1]["table"], "row": "2025-Q4", "column": "spend_millions", "value": "1"}, "no figure")):  # that quarter is held
        story = copy.deepcopy(good)
        story["figures"][1] |= change
        assert told in insight.problems_of(h, story)[0]


def test_a_count_of_states_says_over_which_period(ready):
    """The first sample page said 10 states where the year's count was 16: it gave the quarter's count beside a year's change."""
    h, (_, good) = ready
    find = lambda title: next(t for t in h["tables"].values() if t.title.startswith(title))
    year, quarter = find("The largest approved changes"), find("Zepbound in the other states")

    def wrong(comparison, table, row, column):
        value = next(r for r in table.rows if r[0] == row)[table.columns.index(column)]
        story = copy.deepcopy(good) | {"comparison": "The price was {f4} in the typical state too. " + comparison}
        story["figures"].append({"id": "f5", "table": table.id, "row": row, "column": column, "value": str(value)})
        return " ".join(insight.problems_of(h, story))

    fell = "states_spend_down_over_30_pct"
    assert wrong("Only {f5} states saw spending fall by more than 30% in Q1 2026.", quarter, LAST, fell) == "f5 counts states that moved from the quarter before. Say that in the same sentence"
    assert "from the quarter before" in wrong("It fell by more than 30% in {f5} states over the same year.", quarter, LAST, fell)
    assert wrong("It fell by more than 30% in {f5} states from the quarter before.", quarter, LAST, fell) == ""
    assert "from a year before" in wrong("It fell by more than 30% in {f5} states.", year, "Zepbound", fell)
    assert wrong("Over the same year, it fell by more than 30% in {f5} states, so no other state fell further.", year, "Zepbound", fell) == ""
    # A sentence can take its period from the one before it, unless that one names both periods
    assert wrong("Over the same year, prices moved together. It fell by more than 30% in {f5} states.", year, "Zepbound", fell) == ""
    assert "from the quarter before" in wrong("Over the same year, prices moved together. Only {f5} states saw it fall by more than 30%.", quarter, LAST, fell)
    assert "from a year before" in wrong("It moved over the year and from the quarter before. It fell by more than 30% in {f5} states.", year, "Zepbound", fell)
    # "Not only Illinois" needs one other state, so the count before it is enough. "Only Illinois" isn't covered by it
    fine = "Over the same year, it fell by more than 30% in {f5} states. "
    assert wrong(fine + "So it is not a change in Illinois alone.", year, "Zepbound", fell) == "" == wrong(fine + "It isn't local, and not something only Illinois did.", year, "Zepbound", fell)
    assert "speaks for every state" in wrong(fine + "So it is Illinois alone.", year, "Zepbound", fell)
    assert "speaks for every state" in wrong(fine + "It did not stop, so only Illinois moved.", year, "Zepbound", fell)
    assert "speaks for every state" in wrong("So it is not a change in Illinois alone.", year, "Zepbound", fell)  # no count before it
    # How many states reported a drug says nothing about how it moved there
    assert "speaks for every state" in wrong("Other states did not see it: {f5} states reported it.", quarter, LAST, "states_reporting")


def test_a_state_that_stopped_paying_counts_as_a_fall(tmp_path):
    con = duckdb.connect(str(tmp_path / "x.duckdb"))
    con.execute("create table int_drugs as select 'n' as ndc, 'Gone' as drug")
    con.execute("create table int_ndc_quarter (version_recency int, state text, ndc text, quarter_start date, units double, prescriptions double, spend double)")
    for state, before, now in (("IL", 100, 100), ("WI", 100, None), ("OH", 100, "hidden"), ("IA", 100, 50), ("MO", 100, 90), ("KY", None, 100)):
        for day, spend in (("2025-01-01", before), ("2026-01-01", now)):
            if spend is not None:
                n = None if spend == "hidden" else spend
                con.execute("insert into int_ndc_quarter values (1, ?, 'n', ?, ?, ?, ?)", [state, day, n, n, n])
    got = handoff.over_a_year(con, "2026-Q1", ["Gone"])["Gone"]
    assert (got["spend_down"], got["spend_up"], got["price_down"], got["price_up"]) == (2, 0, 0, 0)  # WI and IA. OH is hidden, and KY is new


def test_a_figure_named_by_its_cause_is_found(ready):
    h, (wegovy, _) = ready
    r, = [r for r in h["reasons"] if r["drug"] == "Wegovy"]
    f = next(f for f in r["figures"] if f["column"] == "spend_change_pct")
    story = copy.deepcopy(wegovy)
    story["why"] = "In Q1 2026 alone, spending fell {f3} from the quarter before, when coverage for weight loss ended."
    story["figures"][2] |= {"table": r["id"], "row": "Wegovy", "column": f["column"], "value": f["value"]}
    assert insight.problems_of(h, story) == []
    # Causes and tables get other numbers once something else is approved. A saved story still finds its own
    kept, later = json.loads(json.dumps(insight.to_keep(h, story))), copy.deepcopy(h)
    behind = next(t for t in later["tables"].values() if t.columns[0] == "figure")
    behind.rows = [(row[0].replace(r["id"] + ".", "c77."), "c77" if row[1] == r["id"] else row[1], *row[2:]) for row in behind.rows]
    next(x for x in later["reasons"] if x["drug"] == "Wegovy")["id"] = "c77"
    later["tables"] = {f"T{i + 50}": t for i, t in enumerate(later["tables"].values())}
    for number, t in later["tables"].items():
        t.id = number
    assert insight.problems_of(later, insight.from_kept(later, kept)) == [] and insight.problems_of(later, story)


def test_a_settled_cause_cannot_be_left_out(ready):
    h, (wegovy, _) = ready
    assert insight.problems_of(h, wegovy) == []
    assert "the audit settled why Wegovy moved" in " ".join(insight.problems_of(h, wegovy | {"reviewed_causes": []}))
    assert insight.problems_of(h, wegovy, {"Wegovy"}) == ["another story is already about Wegovy"]


def test_what_may_be_said_about_all_spending(ready):
    h, _ = ready
    fell = h["total"]["change_from_last_quarter"] < 0
    right, wrong = ("fell", "rose") if fell else ("rose", "fell")
    assert insight.total_problem(h, f"Total spending {right} last quarter.", {}) is None
    assert "says otherwise" in insight.total_problem(h, f"Total spending {wrong} last quarter.", {})
    assert "isn't settled" in insight.total_problem(h, f"Overall spending {right} over the year.", {})
    assert insight.total_problem(h, "Spending on Zepbound fell.", {}) is None


def figure(value, kind="percent", change=True, where=ILLINOIS):
    return Figure("Zepbound", "spending", where, "2026-Q1", "2025-Q1" if change else None, kind, value)


@pytest.mark.parametrize("said, reads, wrong", [
    ("It fell {f1}, to {f3}.", "It fell 45%, to $20.1 million.", None),
    ("It was {f1}%.", "It was down 45%.", None),
    ("It rose only {f2}.", "It rose only 4.2%.", None),
    ("A {f1} drop.", "A 45% drop.", None),
    ("It rose {f1}.", None, "but the text says 'rose'"),
    ("It fell from {f4} to {f5}.", "It fell from 43,957 to 43,804.", None),
    ("It rose from {f4} to {f5}.", None, "but the text says 'rose'"),  # the text says so, but {f4} is larger
    ("It fell to {f1}.", None, "not a level"),
    ("It rose by {f3}.", None, "not a change"),
    ("The price also fell, by {f1}.", "The price also fell, by 45%.", None),
    ("The price rose there too, by {f1}.", None, "but the text says 'rose'"),
    ("The price changed by {f1}.", None, "can't follow 'by' here"),
    ("It was {f6} in 2026-Q1.", "It was unchanged in Q1 2026.", None),
    ("Just {f7} states moved.", "Just 1 state moved.", None),
    ("It costs {f8}, {f9} the national price.", "It costs $3,681, 1.08 times the national price.", None),
])
def test_code_writes_the_figures(said, reads, wrong):
    level = lambda v, kind: figure(v, kind, change=False)
    figures = {"f1": figure(-44.6), "f2": figure(4.2), "f3": level(20.144, "millions"), "f4": level(43957, "count"), "f5": level(43804, "count"), "f6": figure(0.0),
               "f7": figure(1, "count", False, STATES), "f8": level(3680.8651, "dollars"), "f9": level(1.076, "times")}
    text, problems = fill(said, figures)
    if wrong:
        assert wrong in " ".join(problems).replace("the text says 'rose', but", "but the text says 'rose'")
    else:
        assert (text, problems) == (reads, [])


def test_the_budget_covers_a_whole_reply():
    model = settings.WRITER
    assert Budget(model.case_limit).reserve(insight.most(model, 50_000) * 2)
