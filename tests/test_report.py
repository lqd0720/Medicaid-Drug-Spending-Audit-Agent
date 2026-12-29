"""The report page: its figures are the database's, it needs nothing from outside, and it never hides what it is."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import duckdb
import pytest
from test_handoff import LAST, cms, made, model, person  # noqa: F401

from agent import handoff, settings
from agent import run as audit
from pipeline.config import ROOT
from pipeline.load import connect
from report import build as report


def read(path):
    """The data a finished page holds, read the way the browser does."""
    return json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', path.read_text(), re.S)[1])


def ask(cms, sql, *given):  # noqa: F811
    with duckdb.connect(str(cms.dir / "audit.duckdb"), read_only=True) as con:
        return con.execute(sql, list(given)).fetchall()


def test_the_page_holds_what_the_database_says(cms):  # noqa: F811
    path = report.build(cms.dir)
    page = read(path)
    assert path.parent == cms.dir / "reports" and (path.parent / "latest.html").read_text() == path.read_text()
    board, quarter = page["dashboard"], page["quarter"]
    spend, share = ask(cms, "select spend::double, approved_share::double from dashboard_summary where level = 'state' and quarter = ?", quarter)[0]
    assert (board["total"]["spend"], board["total"]["approved_share"]) == pytest.approx((spend, share))
    assert sum(t["approved"] + t["review"] for t in board["types"]) == pytest.approx(spend)
    b = board["bridge"]  # the steps lead from last quarter's total to this one's, with nothing left over
    assert b["before"] + b["price"] + b["volume"] + b["review"] + b["hidden"] == pytest.approx(b["now"]) and b["now"] == pytest.approx(spend)
    for q in board["quarters"]:
        assert q["approved"] + q["review"] + q["error"] == pytest.approx(q["spend"])
    held = {(d, q) for d, q in ask(cms, "select drug, quarter from number_status where state = 'IL' and status = 'held' and quarter = ?", page["audited"])}
    assert held == {(f["drug"], f["quarter"]) for f in page["errors"] + page["waiting"] if f["quarter"] == page["audited"]}
    assert "Ozempic" not in {r["name"] for k in ("up", "down", "compared") for r in board[k]}  # held, so never among the approved changes


def test_the_page_needs_nothing_from_outside(made):  # noqa: F811
    html = report.page(report.page_data(made.dir))
    assert "default-src 'none'" in html and not re.search(r"\bsrc=|<link|@import|url\(|fetch\(|XMLHttpRequest|innerHTML", html)
    assert set(re.findall(r"https?://[^\s\"'<]+", html.split('id="data">')[0] + html.split("</script>")[1])) <= {"http://www.w3.org/2000/svg"}
    assert not re.search(r"/\*(STYLE|SCRIPT|DATA)\*/", html)


def test_text_in_the_data_cannot_become_code():
    nasty = {"x": "</script><script>alert(1)</script> /*SCRIPT*/ <!--"}
    out = report.as_json(nasty)
    assert "<" not in out and json.loads(out) == nasty
    with pytest.raises(ValueError):
        report.as_json({"x": float("nan")})


@pytest.mark.skipif(not shutil.which("node"), reason="node isn't installed")
def test_the_chart_script_is_valid():
    assert subprocess.run(["node", "--check", str(ROOT / "report" / "page.js")], capture_output=True).returncode == 0


def test_a_planted_copy_says_so_and_stays_apart(cms):  # noqa: F811
    ours = {p: p.stat().st_mtime_ns for p in (ROOT / "reports").glob("*")}
    assert read(report.build(cms.dir))["planted"] is False
    with connect(cms.dir) as con:
        con.execute("create table ops.planted as select now() as planted_at")
    path = report.build(cms.dir)
    assert read(path)["planted"] is True and cms.dir in path.parents
    assert ours == {p: p.stat().st_mtime_ns for p in (ROOT / "reports").glob("*")}
    assert report.folder(ROOT / "data") == ROOT / "reports" and report.folder(ROOT / "data" / "demo" / "a") == ROOT / "data" / "demo" / "a" / "reports"


def test_too_little_approved_means_an_earlier_quarter_or_no_charts(made, monkeypatch):  # noqa: F811
    shares = dict(ask(made, "select quarter, approved_share::double from dashboard_summary where level = 'state' and quarter <= ?", LAST))
    assert shares[LAST] < max(shares.values())
    monkeypatch.setattr(settings, "MIN_APPROVED", max(shares.values()))
    page = report.page_data(made.dir)
    assert page["audited"] == LAST and page["quarter"] == max(q for q, s in shares.items() if s == max(shares.values())) < LAST
    assert page["no_charts"] is None and page["dashboard"]
    monkeypatch.setattr(settings, "MIN_APPROVED", 1.01)  # no quarter passes: only the error report
    page = report.page_data(made.dir)
    assert page["quarter"] == LAST and page["dashboard"] is None and "no quarter has" in page["no_charts"] and page["waiting"]


def test_an_unfinished_audit_leaves_only_the_error_report(cms, model):  # noqa: F811
    model.status = 500
    assert audit.run(cms.dir, 1.0) == 1
    page = report.page_data(cms.dir)
    assert page["dashboard"] is None and "didn't finish" in page["no_charts"] and page["waiting"]
    model.status = 200
    assert audit.run(cms.dir, 1.0) == 0
    assert report.page_data(cms.dir)["dashboard"]


def test_a_stopped_run_gets_a_page_that_says_why(cms, capsys):  # noqa: F811
    good = report.build(cms.dir)
    with connect(cms.dir) as con:
        con.execute("update ops.runs set status = 'stopped', detail = 'sdud_2026: 5 rows, down from 900 in the previous version'")
    path = report.build(cms.dir)
    page = read(path)
    assert path.stem.endswith("stopped") and (path.parent / "latest.html").read_text() == path.read_text()
    assert page["failed"].startswith("the 2026 spending file: 5 rows") and page["last_good"] == good.name and "dashboard" not in page
    assert read(report.build(cms.dir))["last_good"] == good.name  # never another stopped page
    with connect(cms.dir) as con:
        con.execute("update ops.runs set status = 'running'")
    before = sorted(path.parent.glob("*"))
    report.refresh(cms.dir)  # nothing to say yet, and the other command must not fail
    assert "still running" in capsys.readouterr().err and sorted(path.parent.glob("*")) == before


def test_what_the_file_checks_noted_is_shown(cms):  # noqa: F811
    with connect(cms.dir) as con:
        last, = con.execute("select run_id from ops.runs order by started_at desc limit 1").fetchone()
        con.execute("delete from ops.health_findings")
        for run_id, dataset, state, detail in ((last, "sdud_2026", None, "5 rows with x"), (last, "sdud_2025", "IL", "MCOU: 9 rows"), (last, "sdud_2025", "AK", "FFSU: 3 rows"), ("old", "sdud_2025", "IL", "gone")):
            con.execute("insert into ops.health_findings values (?, 'finding', 'x', ?, ?, '2025-Q1', ?)", [run_id, dataset, state, detail])
    assert [(n["about"], n["ours"], n["detail"]) for n in report.page_data(cms.dir)["file_notes"]] == [
        ("IL", True, "Managed care: 9 rows"), ("AK", False, "Paid directly by the state: 3 rows"), ("The 2026 spending file", True, "5 rows with x")]


def test_the_error_report_follows_the_audit(cms, model):  # noqa: F811
    before = next(f for f in report.page_data(cms.dir)["waiting"] if (f["drug"], f["quarter"]) == ("Ozempic", LAST))
    assert before["cause"] == "not reviewed yet" and before["flags"]
    assert audit.run(cms.dir, 1.0) == 0
    page = report.page_data(cms.dir)
    after = next(f for f in page["errors"] if (f["drug"], f["quarter"]) == ("Ozempic", LAST))
    assert after["cause"] == "spending is wrong for the quantity" and len(after["evidence"]) == 2 and "7654321.09" in after["explanation"]
    assert [f["dollars"] for f in page["errors"]] == sorted((f["dollars"] for f in page["errors"]), reverse=True)
    assert next(r["by"] for r in page["released"] if r["drug"] == "Wegovy") == "the audit agent"

    # A saved figure that no longer matches the data is left out, and so is an explanation that quotes it
    with connect(cms.dir) as con:
        con.execute("update ops.decisions set evidence = replace(evidence, '7.654', '9.999'), explanation = 'Spending was 9.999 million (T1, row r1).' where drug = 'Ozempic'")
    stale = next(f for f in report.page_data(cms.dir)["errors"] if (f["drug"], f["quarter"]) == ("Ozempic", LAST))
    assert (len(stale["evidence"]), stale["outdated"], stale["explanation"], stale["explanation_outdated"]) == (1, 1, None, True)


def test_a_story_gets_a_chart_that_agrees_with_its_figures(made):  # noqa: F811
    stories = [{"drugs": ["Zepbound", "Ozempic", "Wegovy"]}, {"drugs": []}]
    with duckdb.connect(str(made.dir / "audit.duckdb"), read_only=True) as con:
        report.story_charts(con, LAST, stories)
        year = handoff.over_a_year(con, LAST, ["Zepbound", "Wegovy"])
        held = {(d, q) for d, q in con.execute("select drug, quarter from number_status where state = 'IL' and status = 'held'").fetchall()}
        every = handoff.every_quarter(con, LAST, ["Zepbound", "Wegovy", "Ozempic"])
    assert stories[1]["charts"] == []
    zepbound = stories[0]["charts"][0]
    assert (zepbound["drug"], zepbound["what"], zepbound["mine_text"], zepbound["typical_text"]) == ("Zepbound", "price", "-50%", "-50%")  # its price halved
    assert "Ozempic" not in {c["drug"] for c in stories[0]["charts"]}  # held, so it gets no chart
    for c in stories[0]["charts"]:
        kind, last = {"used": "used", "price": "price"}[c["what"]], c["quarters"][-1]
        assert (last["mine"] - 100, last["typical"] - 100) == pytest.approx((year[c["drug"]][kind], year[c["drug"]][f"typical_{kind}"]))
        assert next(q for q in c["quarters"] if q["quarter"] == c["base"])["mine"] == pytest.approx(100)
    gap = next(q for q in zepbound["quarters"] if q["quarter"] == "2025-Q4")
    assert gap["is_held"] and gap["mine"] is None and gap["prescriptions"] is None and gap["typical"]
    assert held and {(r["drug"], r["quarter"]) for r in every if r["is_held"]} == {(d, q) for d, q in held if d in ("Zepbound", "Wegovy", "Ozempic")}
    assert all(r["prescriptions"] is r["used"] is r["price"] is None for r in every if r["is_held"])


CHROME = next((c for c in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", shutil.which("google-chrome"), shutil.which("chromium")) if c and Path(c).exists()), None)


def drawn(html, tmp_path):
    """What a browser makes of the page, and anything it complained about."""
    path = tmp_path / "page.html"
    path.write_text(html)
    done = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={tmp_path / 'profile'}", "--virtual-time-budget=2000",
                           "--enable-logging=stderr", "--dump-dom", path.as_uri()], capture_output=True, text=True, timeout=60)
    return done.stdout, [line for line in done.stderr.split("\n") if "CONSOLE" in line]


@pytest.mark.skipif(not CHROME, reason="Chrome isn't installed")
def test_charts_come_first_then_stories_then_problems(made, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(settings, "MIN_APPROVED", 0.01)
    page = report.page_data(made.dir)
    story = {"title": "A title", "drugs": ["Zepbound"], "what_changed": "It fell.", "why": "A cut was announced. [1]", "comparison": "So did others.", "next_step": "Wait.",
             "label": "possible", "causes": [], "figures": [], "in_review": [], "sources": [],
             "web": [{"drug": "Zepbound", "title": "News", "site": "example.org", "url": "https://example.org/a", "quote": "Zepbound costs less.", "when": "2025-11"}]}
    with duckdb.connect(str(made.dir / "audit.duckdb"), read_only=True) as con:
        report.story_charts(con, page["quarter"], [story])
    heads = lambda dom: re.findall(r"<h2[^>]*>(.*?)</h2>", dom)
    dom, errors = drawn(report.page(page | {"insight": {"written": page["made"], "model": "m", "stories": [story], "outdated": 0}}), tmp_path)
    assert not errors and heads(dom) == ["Dashboard", "What it means", "What needs attention"]
    assert "Zepbound: price by quarter" in dom and 'href="https://example.org/a"' in dom and 'href="#attention"' in dom
    dom, errors = drawn(report.page(page | {"dashboard": None, "insight": None, "no_charts": "the audit didn't finish"}), tmp_path)
    assert not errors and heads(dom) == ["What needs attention"] and "the audit didn" in dom
    stopped = {k: page[k] for k in ("state", "made", "planted")} | {"failed": "the 2026 spending file: 5 rows", "last_good": "2026-12-28_2026-Q1.html"}
    dom, errors = drawn(report.page(stopped), tmp_path)
    assert not errors and "the 2026 spending file: 5 rows" in dom and 'href="2026-12-28_2026-Q1.html"' in dom and not heads(dom)


def test_a_quarter_held_as_a_whole_is_checked_like_the_rest(cms):  # noqa: F811
    """Its explanation is the first thing on the page, so an outdated figure must not survive there either."""
    data = report.open_data(cms.dir / "audit.duckdb")
    said = {"explanation": "Prescriptions fell 29%.", "decided_at": report.PLAIN_PRICES,
            "evidence": json.dumps([{"sql": "select 31", "value": "31", "shows": "a", "column": "b", "row": "c"}, {"sql": "select 12", "value": "29", "shows": "a", "column": "b", "row": "c"}])}
    x = report.checked(data, said)
    assert (len(x["evidence"]), x["outdated"], x["explanation"], x["explanation_outdated"]) == (1, 1, None, True)
    assert report.checked(data, said | {"explanation": "Prescriptions fell a lot (T4, row r1)."})["explanation"] == "Prescriptions fell a lot."


def test_an_explanation_with_an_old_price_percentage_is_left_out(made):  # noqa: F811
    """Price changes used to be measured another way. An explanation from then may quote them without citing them."""
    data = report.open_data(made.dir / "audit.duckdb")
    x = {"evidence": "[]", "explanation": "The price per unit fell 57%.", "decided_at": report.PLAIN_PRICES - report.timedelta(hours=1), "price_change_pct": -0.446, "price_shift": -0.574}
    assert report.checked(data, x)["explanation"] is None
    assert report.checked(data, x | {"explanation": "The price per unit fell 45%, and use 12.5%."})["explanation"]
    assert report.checked(data, x | {"decided_at": report.PLAIN_PRICES})["explanation"]  # written since: 57% is something else


def test_the_page_names_who_approved_a_number(cms):  # noqa: F811
    by = lambda: next(r["by"] for r in report.page_data(cms.dir)["released"] if r["drug"] == "Ozempic")
    person(cms, "Ozempic", LAST, "approve", "price_change")
    assert by() == "the owner"
    with connect(cms.dir) as con:  # made for the owner by someone else, so the page must not say it was the owner
        con.execute("update ops.decisions set model = 'Somebody, asked by the owner'")
    assert by() == "Somebody, asked by the owner"
