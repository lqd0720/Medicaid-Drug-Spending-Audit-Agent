"""The report page: its figures are the database's, it needs nothing from outside, and it never hides what it is."""
import json
import re
import shutil
import subprocess

import duckdb
import pytest
from test_handoff import LAST, cms, made, model, person  # noqa: F401

from agent import run as audit
from agent import settings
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


def test_too_little_approved_falls_back_to_an_earlier_quarter(made, monkeypatch):  # noqa: F811
    shares = dict(ask(made, "select quarter, approved_share::double from dashboard_summary where level = 'state' and quarter <= ?", LAST))
    assert shares[LAST] < max(shares.values())
    monkeypatch.setattr(settings, "MIN_APPROVED", max(shares.values()))
    page = report.page_data(made.dir)
    assert page["audited"] == LAST and page["quarter"] == max(q for q, s in shares.items() if s == max(shares.values())) < LAST
    monkeypatch.setattr(settings, "MIN_APPROVED", 1.01)  # no quarter passes: the newest one, and the page says how little is approved
    assert report.page_data(made.dir)["quarter"] == LAST


def test_an_unfinished_pipeline_makes_no_page_and_breaks_nothing(cms, capsys):  # noqa: F811
    with connect(cms.dir) as con:
        con.execute("update ops.runs set status = 'failed'")
    report.refresh(cms.dir)
    assert "didn't finish" in capsys.readouterr().err and not (cms.dir / "reports").exists()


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
    assert len(stale["evidence"]) == 1 and stale["explanation"] is None


def test_the_page_names_who_approved_a_number(cms):  # noqa: F811
    by = lambda: next(r["by"] for r in report.page_data(cms.dir)["released"] if r["drug"] == "Ozempic")
    person(cms, "Ozempic", LAST, "approve", "price_change")
    assert by() == "the owner"
    with connect(cms.dir) as con:  # made for the owner by someone else, so the page must not say it was the owner
        con.execute("update ops.decisions set model = 'Somebody, asked by the owner'")
    assert by() == "Somebody, asked by the owner"
