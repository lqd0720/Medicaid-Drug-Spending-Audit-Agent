"""The web version and the comparison: a fact needs its quote on a real page, and nothing on the page says which version is which.

A stand-in answers instead of the model and the web, so no test costs money or leaves this computer.
"""
import json
import re

import anthropic
import httpx2
import pytest
from test_agent import use
from test_handoff import cms, made, says  # noqa: F401
from test_insight import tells

from agent import handoff, insight, settings, web
from agent import run as audit
from agent.investigate import Budget
from evaluation import compare

URL, PAGE = "https://example.org/zepbound", "News, 4 November 2025\nZepbound’s list price fell in November 2025 after a federal agreement.\nOther words follow here, on a page that also names the drug."
FACT = {"claim": "A federal agreement cut the list price of Zepbound in November 2025.", "url": URL, "quote": "Zepbound's list price fell in November 2025 after a federal agreement.", "when": "2025-11"}


def message(model, content, stop, searches=0):
    return httpx2.Response(200, json={"id": "m", "type": "message", "role": "assistant", "model": model, "stop_reason": stop, "stop_sequence": None, "content": content,
                                      "usage": {"input_tokens": 1000, "output_tokens": 100, "server_tool_use": {"web_search_requests": searches, "web_fetch_requests": 0}}})


@pytest.fixture
def paid(monkeypatch):
    """Replaces the paid service. paid.facts is what it hands in for Zepbound, try by try; paid.sent is every request."""
    class Paid:
        sent, facts, unfinished = [], [[FACT]], False

    def answer(request):
        body = json.loads(request.content)
        first, names = body["messages"][0]["content"], [t["name"] for t in body["tools"]]
        Paid.sent.append(body)
        if "submit_facts" in names:
            turn = sum(m["role"] == "assistant" for m in body["messages"])
            if "Drug: Zepbound" not in first:
                return message(body["model"], [use("submit_facts", facts=[])], "tool_use")
            if turn == 0:
                return message(body["model"], [{"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "x"}},
                                               {"type": "web_search_tool_result", "tool_use_id": "s1", "content": [
                                                   {"type": "web_search_result", "url": URL, "title": "A price cut", "encrypted_content": "x", "page_age": None}]}],
                               "pause_turn" if Paid.unfinished else "end_turn", 1)
            if turn == 1:
                return message(body["model"], [use("read_page", url=URL, words=["price"])], "tool_use")
            return message(body["model"], [use("submit_facts", facts=Paid.facts[min(turn - 2, len(Paid.facts) - 1)])], "tool_use")
        if names == ["submit_stories"]:
            stories = tells(first)
            if "# Facts from outside the data" in first:
                stories[1]["why"] = "The price was {f3}. A federal agreement cut its list price in November 2025 {w1}, which may explain it."
            return message(body["model"], [use("submit_stories", stories=stories)], "tool_use")
        return message(body["model"], [use("submit_findings", findings=[{"number": "n1", "other_drug": "", "explanation": "x", **says(first)}])], "tool_use")

    Paid.sent, Paid.facts, Paid.unfinished = [], [[FACT]], False
    client = anthropic.Anthropic(api_key="test", max_retries=0, base_url="http://offline.test",
                                 http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(answer)))
    monkeypatch.setattr(anthropic, "Anthropic", lambda **_: client)
    monkeypatch.setattr(web, "download", lambda url: PAGE)
    return Paid


@pytest.fixture
def h(cms, paid):  # noqa: F811
    assert audit.run(cms.dir, 1.0) == 0
    paid.sent.clear()
    return handoff.build(cms.dir / "audit.duckdb")


def test_the_page_never_says_which_version_is_which(h, cms, paid, tmp_path, capsys, monkeypatch):  # noqa: F811
    assert compare.run(cms.dir, 5.0, tmp_path / "c") == 0
    said, shown = capsys.readouterr().out, (tmp_path / "c" / "read.html").read_text()
    assert not re.search(r"haiku|sonnet|claude", said + shown + "".join((tmp_path / "c" / f"{x}.json").read_text() for x in "ABC"), re.I)
    full = json.loads((tmp_path / "c" / "key.json").read_text())
    key = {x: k["version"] for x, k in full.items()}
    assert sorted(key.values()) == ["Haiku", "Haiku with web search", "Sonnet"]
    assert sum(k["cost"] for k in full.values()) == pytest.approx(float(re.search(r"\$([\d.]+) in all", said)[1]), abs=1e-4)
    found = {k: json.loads((tmp_path / "c" / f"{x}.json").read_text())["stories"] for x, k in key.items()}
    assert [len(v) for v in found.values()] == [2, 2, 2]
    cited = found["Haiku with web search"][1]
    assert cited["why"].endswith("A federal agreement cut its list price in November 2025 [1], which may explain it.") and cited["web"][0]["url"] == URL
    assert cited["label"] == "possible" and found["Haiku"][1]["web"] == []  # a web page never makes a cause surer
    # All three got the same tables and the same instructions. Only the web version got more
    asked = [b for b in paid.sent if b["tools"][-1]["name"] == "submit_stories"]
    plain, more = [b for b in asked if "# Facts from outside" not in b["messages"][0]["content"]], [b for b in asked if "# Facts from outside" in b["messages"][0]["content"]]
    assert len(plain) == 2 and len(more) == 1 and plain[0]["messages"] == plain[1]["messages"] and plain[0]["system"] == plain[1]["system"]
    assert {b["model"] for b in plain} == {settings.WRITER.id, settings.OTHER_WRITER.id} and more[0]["model"] == settings.WRITER.id
    assert more[0]["messages"][0]["content"].startswith(plain[0]["messages"][0]["content"]) and more[0]["system"].startswith(plain[0]["system"])
    # Only --reveal says which is which
    monkeypatch.setattr(compare, "FOLDER", tmp_path)
    monkeypatch.setattr("sys.argv", ["compare", "--reveal"])
    assert compare.main() == 0
    told = capsys.readouterr().out
    assert all(f"Version {x}: {k}, $" in told for x, k in key.items())
    # Nothing was saved for the report page
    assert insight.for_page(cms.dir / "audit.duckdb", h["quarter"])["written"] is None


@pytest.mark.parametrize("change, told", [
    ({"quote": "Zepbound's list price fell by half in November 2025 after a federal agreement."}, "word for word"),
    ({"url": "https://example.org/other"}, "a page you read"),
    ({"when": "2023-11"}, "have moved this year"),
    ({"when": "November"}, "the date is missing"),
    ({"claim": "The price fell by 35% in November 2025."}, "the claim has a number"),
    ({"claim": "A federal agreement led to lower spending on Zepbound in November 2025."}, "Say only what happened"),
    ({"quote": "Other words follow here, on a page that also names the drug."}, "name Zepbound"),
    ({"quote": "a federal agreement."}, "one or two whole sentences"),
])
def test_a_fact_needs_its_quote_on_the_page(h, paid, tmp_path, change, told):
    paid.facts = [[FACT | change], [FACT | change]]
    facts, found = web.research(anthropic.Anthropic(), h, Budget(5.0), tmp_path, ["Zepbound"])
    assert facts == [] and told in str(paid.sent[-1]["messages"][-1]["content"])
    paid.sent.clear()
    paid.facts = [[FACT | change], [FACT]]  # it gets one correction
    facts, found = web.research(anthropic.Anthropic(), h, Budget(5.0), tmp_path, ["Zepbound"])
    assert [f["id"] for f in facts] == ["w1"] and found[0].searches == 1 and found[0].cost == pytest.approx(4 * (1000 * 0.1 + 100 * 0.5) / 1e6 + 0.01)


def test_the_searches_leave_enough_for_the_others(h, paid, tmp_path, monkeypatch):
    monkeypatch.setattr(compare, "RESEARCH", 0.02)  # less than one drug may need
    done = compare.versions(anthropic.Anthropic(), h, Budget(1.0), tmp_path)
    assert all(x["stopped"] == "the spending limit was reached" for x in done[compare.WEB]["research"]) and not any("submit_facts" in str(b["tools"]) for b in paid.sent)
    assert [len(v["stories"]) for v in done.values()] == [2, 2, 2] and len(list(tmp_path.glob("log-*.json"))) == 3
    paid.sent.clear()
    done = compare.versions(anthropic.Anthropic(), h, Budget(0.03), tmp_path / "poor")  # room for Haiku alone
    assert [v["stopped"] for v in done.values()] == [None, None, "the spending limit was reached"] or done["Sonnet"]["stories"] == []


def test_a_refused_story_is_shown_with_its_reason(h):
    good = tells(handoff.text(h))[1]
    no_figure = good | {"figures": [f | {"value": "999"} for f in good["figures"]]}
    shown = compare.refused(h, [good | {"problems": ["the why types a number"]}, no_figure | {"problems": ["f1 is wrong"]}])
    assert [s["title"] for s in shown] == [good["title"]]
    page = compare.page(h, {"A": {"stories": [], "refused": shown}, "B": {"stories": [insight.card(h, good)], "refused": []}})
    assert page.count("Refused by code") == 1 and "<li>the why types a number</li>" in page


def test_a_paused_search_goes_on(h, paid, tmp_path):
    paid.unfinished = True
    facts, _ = web.research(anthropic.Anthropic(), h, Budget(5.0), tmp_path, ["Zepbound"])
    assert len(facts) == 1 and [m["role"] for m in paid.sent[1]["messages"]] == ["user", "assistant"]


def test_the_research_stops_at_its_limit(h, paid, tmp_path):
    facts, (found,) = web.research(anthropic.Anthropic(), h, Budget(0.01), tmp_path, ["Zepbound"])
    assert facts == [] and found.stopped == "the spending limit was reached" and paid.sent == []


def test_what_a_story_may_do_with_an_outside_fact(h):
    con = h | {"web": [FACT | {"id": "w1", "drug": "Zepbound", "title": "t", "site": "example.org"}, FACT | {"id": "w2", "drug": "Ozempic", "title": "t", "site": "example.org"}]}
    good = tells(handoff.text(h))[1]
    wrong = lambda **change: " ".join(insight.problems_of(con, good | change))
    cited = "The price was {f3}. A federal agreement cut its list price in November 2025 {w1}, which may explain it."
    assert wrong(why=cited) == "" and wrong(why="The price was {f3}, which may be a cut. A federal agreement cut its list price in November 2025. {w1}") == ""
    assert "outside the tables: federal" in wrong(why=cited.replace(" {w1}", ""))  # not without its source
    assert "outside the tables: federal" in wrong(why=cited + " More federal rules may follow.")  # and only in the sentence that cites it
    assert "types a number (35%" in wrong(why=cited.replace("in November 2025", "by 35%"))
    assert "no outside fact w9" in wrong(why=cited.replace("w1", "w9"))
    assert "w2 is about Ozempic" in wrong(why=cited.replace("w1", "w2"))
    assert "what_changed can't use" in wrong(what_changed=good["what_changed"] + " A price cut came first {w1}.")
    assert "must say may" in wrong(why="The price was {f3}. A federal agreement cut its list price in November 2025 {w1}.")


def test_web_facts_stay_with_the_stories_and_are_looked_up_once(h, cms, paid):  # noqa: F811
    lookups = lambda: sum("submit_facts" in str(b["tools"]) and len(b["messages"]) == 1 for b in paid.sent)
    shown = lambda: insight.for_page(cms.dir / "audit.duckdb", h["quarter"])
    assert insight.run(cms.dir, 0.4) == 0
    first, cited = lookups(), shown()["stories"][1]
    assert first == len(h["changes"]) and cited["web"][0]["url"] == URL and "[1]" in cited["why"] and cited["label"] == "possible"
    asked = len(paid.sent)
    assert insight.run(cms.dir, 0.4) == 0 and len(paid.sent) == asked  # nothing changed, so nothing is asked
    assert insight.run(cms.dir, 0.4, again=True) == 0 and lookups() == first and shown()["stories"][1]["web"]  # new stories, no new searches


def test_a_failed_lookup_is_tried_again(h, cms, paid, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "RESEARCH_LIMIT", 0.01)
    assert insight.run(cms.dir, 0.4) == 0 and insight.for_page(cms.dir / "audit.duckdb", h["quarter"])["stories"][1]["web"] == []
    monkeypatch.setattr(settings, "RESEARCH_LIMIT", 0.3)
    assert insight.run(cms.dir, 0.4) == 0 and insight.for_page(cms.dir / "audit.duckdb", h["quarter"])["stories"][1]["web"]


def test_a_quote_has_to_be_about_the_drug():
    page = "CAPLYTA\nPreferred\nMoved from Non-Preferred to Preferred\nVRAYLAR\nPreferred\nMoved from Non-Preferred to Preferred\nZURZUVAE\nNon-Preferred\nNew limit"
    assert web.about("Moved from Non-Preferred to Preferred", "Vraylar", page) == "VRAYLAR Preferred Moved from Non-Preferred to Preferred"
    assert web.about("Moved from Non-Preferred to Preferred", "Zurzuvae", page) is None  # its name comes after
    assert web.about("Zurzuvae costs less.", "Zurzuvae", page) == "Zurzuvae costs less."
    assert web.EFFECT.search("It launched in January, which pushed down use") and not web.EFFECT.search("The plan moved it from non-preferred to preferred")


def test_only_the_open_web_is_read(monkeypatch):
    assert not any(map(web.public, ("http://127.0.0.1/x", "http://localhost/x", "http://192.168.0.1/", "http://169.254.169.254/latest", "file:///etc/passwd", "https://example.org:8443/", "http://[::1]/")))
    monkeypatch.setattr(web.socket, "getaddrinfo", lambda *_: [(0, 0, 0, "", ("93.184.216.34", 0))])
    assert web.public("https://example.org/a")


class Site:
    """A made-up web site. Each address gives (status, headers, body)."""
    def __init__(self, **pages):
        self.pages, self.headers, self.asked = pages, {}, []

    def get(self, url, **_):
        import requests
        self.asked.append(url)
        status, headers, body = self.pages.get(url.rsplit("/", 1)[1].replace(".txt", ""), (404, {}, b""))
        r = requests.Response()
        r.status_code, r.headers, r.url = status, requests.structures.CaseInsensitiveDict(headers), url
        r._content, r._content_consumed = body, True
        return r


@pytest.mark.parametrize("pages, told", [
    ({"a": (200, {"content-type": "text/html"}, b"<p>Zepbound costs less.</p>" * 40)}, None),
    ({"robots": (200, {}, b"User-agent: *\nDisallow: /"), "a": (200, {"content-type": "text/html"}, b"<p>x</p>")}, "asks scripts not to"),
    ({"a": (302, {"location": "http://127.0.0.1/secret"}, b"")}, "isn't on the open web"),
    ({"a": (302, {"location": "https://example.org/a"}, b"")}, "redirects too often"),
    ({"a": (403, {}, b"")}, "answered 403"),
    ({"a": (200, {"content-type": "application/zip"}, b"PK")}, "neither a web page nor a PDF"),
    ({"a": (200, {"content-type": "text/html"}, b"x" * (web.MAX_BYTES + 1))}, "too large"),
])
def test_a_page_is_read_only_if_the_site_allows_it(monkeypatch, pages, told):
    site = Site(**pages)
    monkeypatch.setattr(web.requests, "Session", lambda: site)
    monkeypatch.setattr(web, "public", lambda url: "127.0.0.1" not in url)
    if told is None:
        assert web.download("https://example.org/a").startswith("Zepbound costs less.")
    else:
        with pytest.raises(web.Refused, match=told):
            web.download("https://example.org/a")
    assert not any("127.0.0.1" in url for url in site.asked)
