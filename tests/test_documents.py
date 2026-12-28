"""The document library, tested against a small local website. Nothing here uses the internet."""
import json
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import duckdb
import pytest

from pipeline import documents

FILLER = "This notice is for enrolled providers. " * 10
LONG_AGO = "update docs.links set checked_at = checked_at - interval 30 day"


def page(title, text, extra=""):
    return f"<html><body><nav>Wegovy menu {extra}</nav><main><h1>{title}</h1><p>{text} {FILLER}</p></main></body></html>"


@pytest.fixture
def site():
    pages, hits = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            status, body = pages.get(self.path, (404, ""))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body if isinstance(body, bytes) else body.encode())

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{server.server_port}"
    end, back = "/blog/2025/09/05/end-weight-loss-coverage", "/blog/2025/12/19/pharmacy-update"
    pages["/list?page=0"] = 200, f'<main><a href="{back}">Pharmacy update</a><a href="/blog/2025/12/01/parking">Parking</a></main>'
    pages["/list?page=1"] = 200, f'<main><a href="{end}">Coverage change</a><a href="/blog/2025/09/01/benefit-dental">Dental benefit</a></main>'
    pages["/list?page=2"] = 200, '<main><a href="/blog/2023/01/01/old-drug-news">Old drug news</a></main>'
    pages[end] = 200, page("Coverage change", "Pharmacies: coverage of GLP\u20111 drugs such as Wegovy for obesity ends October 1.")
    pages[back] = 200, page("Pharmacy update", "Pharmacies: coverage of Wegovy for weight loss returns.")
    pages["/blog/2025/12/01/parking"] = 200, page("Parking", "The garage is closed.")
    pages["/blog/2025/09/01/benefit-dental"] = 200, page("Dental benefit", "Cleanings are covered.")
    yield root, pages, hits
    server.shutdown()


@pytest.fixture
def con():
    con = duckdb.connect()
    con.execute("""create table flags as select 'NC' as state, 'Wegovy' as drug, q::date as quarter_start,
        year(q::date) || '-Q' || quarter(q::date) as quarter from unnest(['2025-10-01', '2026-01-01', '2024-01-01']) t(q)""")
    return con


def go(con, tmp_path, root):
    sources = {"since": "2025-01-01", "notices": [
        {"state": "NC", "url": root + "/list?page={page}", "link": r"^/blog/", "max_pages": 9}]}
    return documents.collect(con, tmp_path, sources, suffix="127.0.0.1", delay=0)


def test_watched_page_finds_the_notice_for_each_flag(con, tmp_path, site):
    root, _, hits = site
    assert go(con, tmp_path, root)["total"] == 2
    top = dict(con.execute("""select f.quarter, d.published from docs.flag_documents f
        join docs.documents d using (doc_id) where rank = 1""").fetchall())
    assert top == {"2025-Q4": date(2025, 9, 5), "2026-Q1": date(2025, 12, 19)}
    # Old notices aren't opened. Notices that aren't about medicines are opened but not kept.
    assert not any("old-drug" in h for h in hits)
    assert con.execute("select status from docs.links where url like '%dental'").fetchone() == ("not relevant",)


def test_second_run_adds_nothing_and_opens_no_notices(con, tmp_path, site):
    root, _, hits = site
    go(con, tmp_path, root)
    hits.clear()
    assert go(con, tmp_path, root) == {"saved": 0, "total": 2}
    assert not any(h.startswith("/blog") for h in hits)


def test_only_changed_text_makes_a_new_version(con, tmp_path, site):
    root, pages, _ = site
    go(con, tmp_path, root)
    url = "/blog/2025/12/19/pharmacy-update"
    pages[url] = 200, page("Pharmacy update", "Pharmacies: coverage of Wegovy for weight loss returns.", extra="new menu")
    con.execute(LONG_AGO)
    assert go(con, tmp_path, root)["saved"] == 0
    pages[url] = 200, page("Pharmacy update", "Correction for pharmacies: Wegovy for weight loss returns in March.")
    con.execute(LONG_AGO)
    assert go(con, tmp_path, root) == {"saved": 1, "total": 2}
    assert con.execute("select count(*) from docs.documents").fetchone() == (3,)


def test_problems_are_recorded_and_the_rest_continues(con, tmp_path, site):
    root, pages, hits = site
    pages["/robots.txt"] = 200, "User-agent: *\nDisallow: /blog/private/"
    bad = {"/blog/fake.pdf": (200, "<html>blocked</html>"), "/blog/broken.pdf": (200, b"%PDF-1.4 not a real pdf"),
           "/blog/refused.pdf": (403, ""), "/blog/private/x.pdf": (200, "secret")}
    pages.update(bad)
    links = "".join(f'<p>12/20/2025 <a href="{u}">Drug notice</a></p>' for u in bad)
    pages["/list?page=0"] = 200, pages["/list?page=0"][1].replace("<main>", "<main>" + links)
    assert go(con, tmp_path, root)["total"] == 2
    failed = dict(con.execute("select url, detail from docs.links where status = 'failed'").fetchall())
    assert set(failed) == {root + u for u in bad}
    assert "no readable text" in failed[root + "/blog/fake.pdf"]
    assert "robots.txt" in failed[root + "/blog/private/x.pdf"]
    assert "/blog/private/x.pdf" not in hits


def test_a_list_that_disappears_is_reported(con, tmp_path, site):
    root, pages, _ = site
    pages["/list?page=0"] = 200, "<main>We have moved!</main>"
    assert go(con, tmp_path, root) == {"saved": 0, "total": 0}
    status, detail = con.execute("select status, detail from docs.watched_pages").fetchone()
    assert status == "failed" and "layout may have changed" in detail


def test_date_beside_the_link(con, tmp_path, site):
    root, pages, _ = site
    pages["/list?page=0"] = 200, """<main><ul><li>9/14/2025 <a href="/blog/a">Drug coverage</a></li>
        <li>9/14/2019 <a href="/blog/b">Old drug coverage</a></li></ul></main>"""
    pages["/blog/a"] = 200, page("Drug coverage", "Pharmacies can dispense Zepbound.")
    go(con, tmp_path, root)
    assert con.execute("select published from docs.documents where url like '%/a'").fetchone() == (date(2025, 9, 14),)
    assert con.execute("select count(*) from docs.links where url like '%/b'").fetchone() == (0,)


def test_a_table_loaded_from_a_data_file(con, tmp_path, site):
    """Illinois's provider notices: the rows are in a separate file and the menus are inside <main>."""
    root, pages, hits = site
    def row(name, day, title):
        return [day[-4:], day, [name, f"/content/soi/hfs/en/n/notice.{name}.html", "false"], title, "Pharmacies"]
    def notice(text, menu=""):
        return 200, f"<main><div>Pharmacy menu {menu}</div><article><p>{text} {FILLER}</p></article><div>Back to top</div></main>"
    pages["/notices"] = 200, '<main><div data-cf-table-api="/content/rows.json"></div></main>'
    pages["/content/rows.json"] = 200, json.dumps({"data": [
        row("a", "February 22, 2024", "Billing outage to end March 1, 2024"), row("b", "March 05, 2024", "Parking"),
        row("c", "December 1, 2023", "Old pharmacy notice")]})
    pages["/n/notice.a.html"] = notice("Pharmacies can't bill for Wegovy.")
    pages["/n/notice.b.html"] = notice("The garage is closed.")
    sources = {"since": "2025-01-01", "notices": [
        {"state": "NC", "url": root + "/notices", "link": r"/notice\.\w+\.html$", "since": "2024-01-01"}]}
    go = lambda: documents.collect(con, tmp_path, sources, suffix="127.0.0.1", delay=0)

    assert go() == {"saved": 1, "total": 1}
    assert con.execute("select title, published from docs.documents").fetchall() == [
        ("Billing outage to end March 1, 2024", date(2024, 2, 22))]
    text, = con.execute("select text from docs.pages").fetchone()
    assert "Wegovy" in text and "menu" not in text and "Back to top" not in text
    assert con.execute("select status from docs.links where url like '%.b.html'").fetchone() == ("not relevant",)
    assert not any("notice.c" in h for h in hits)
    # The weekly check sees the same notice, whatever the menus say.
    pages["/n/notice.a.html"] = notice("Pharmacies can't bill for Wegovy.", menu="new")
    con.execute(LONG_AGO)
    assert go() == {"saved": 0, "total": 1}
    # A new format is reported, not guessed at.
    pages["/content/rows.json"] = 200, '{"data": [["2024", "March 05, 2024"]]}'
    go()
    status, detail = con.execute("select status, detail from docs.watched_pages").fetchone()
    assert status == "failed" and "format may have changed" in detail


def test_notices_that_affect_every_drug(con, tmp_path, site):
    root, pages, hits = site
    edits = "/blog/2025/11/03/managed-care-claim-submission-edits"
    pages["/list?page=0"] = 200, pages["/list?page=0"][1].replace("<main>", f'<main><a href="{edits}">Managed Care Claim Submission Edits</a>')
    pages[edits] = 200, page("Claim Submission Edits", "Claims with a wrong member number are rejected.")
    go(con, tmp_path, root)
    linked = """select quarter, drug, title from docs.flag_documents join docs.documents using (doc_id)
        where title like 'Managed%' order by 1"""
    assert con.execute(linked).fetchall() == [("2025-Q4", None, "Managed Care Claim Submission Edits"),
                                              ("2026-Q1", None, "Managed Care Claim Submission Edits")]
    # One that was turned away under an older rule is read again, once.
    con.execute("delete from docs.documents where title like 'Managed%'")
    con.execute("update docs.links set status = 'not relevant' where title like 'Managed%'")
    assert go(con, tmp_path, root)["saved"] == 1
    hits.clear()
    assert go(con, tmp_path, root)["saved"] == 0 and edits not in hits


def test_unofficial_site_is_rejected(con, tmp_path):
    sources = {"since": "2025-01-01", "notices": [{"state": "NC", "url": "https://example.com/news", "link": "."}]}
    with pytest.raises(ValueError, match="not an official"):
        documents.collect(con, tmp_path, sources)


def test_search_finds_the_right_page(con, tmp_path, site):
    go(con, tmp_path, site[0])
    hits = documents.search_documents(con, ["Wegovy", "ends"], state="NC", start=date(2025, 7, 1), end=date(2025, 12, 31))
    assert hits[0]["published"] == date(2025, 9, 5) and hits[0]["page"] == 1
    assert documents.search_documents(con, ["Wegovy"], state="CA") == []


@pytest.mark.parametrize("text, expected", [
    ("ISSUE DATE November 24, 2025 EFFECTIVE DATE January 1, 2026", date(2025, 11, 24)),
    ("Not covered 10/21/2025 October 21, 2025", date(2025, 10, 21)),
    ("Dec. 11, 2025 MB# 25-039", date(2025, 12, 11)),
    ("Changes, Effective January 1, 2026 04/03/2026", date(2026, 4, 3)),
    ("https://x.gov/web_announcement_3337_20240422.pdf", date(2024, 4, 22)),
    ("https://x.gov/notices/20260410PubComments.pdf", date(2026, 4, 10)),
    ("No date here", None)])
def test_dates(text, expected):
    assert documents.find_date(text) == expected
