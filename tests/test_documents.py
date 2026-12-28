"""The document library, tested against a small local website. Nothing here uses the internet."""
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import duckdb
import pytest

from pipeline import documents

FILLER = "This notice is for pharmacy providers. " * 10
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
    pages[end] = 200, page("Coverage change", "Coverage of GLP\u20111 drugs such as Wegovy for obesity ends October 1.")
    pages[back] = 200, page("Pharmacy update", "Coverage of GLP-1 drugs for weight loss returns.")
    pages["/blog/2025/09/01/benefit-dental"] = 200, page("Dental benefit", "Cleanings are covered.")
    yield root, pages, hits
    server.shutdown()


@pytest.fixture
def con():
    con = duckdb.connect()
    con.execute("create table glp1_drugs as select 'Wegovy injection' as drug, 'Wegovy' as brand, 'semaglutide' as ingredient, 'weight loss' as primary_use")
    con.execute("""create table flags as select 'NC' as state, 'Wegovy injection' as drug, q::date as quarter_start,
        year(q::date) || '-Q' || quarter(q::date) as quarter from unnest(['2025-10-01', '2026-01-01', '2024-01-01']) t(q)""")
    return con


def go(con, tmp_path, root):
    sources = {"since": "2025-01-01", "watch": [
        {"state": "NC", "url": root + "/list?page={page}", "link": r"^/blog/", "max_pages": 9}]}
    return documents.collect(con, tmp_path, sources, suffix="127.0.0.1", delay=0)


def test_watched_page_finds_the_notice_for_each_flag(con, tmp_path, site):
    root, _, hits = site
    assert go(con, tmp_path, root)["total"] == 2
    top = dict(con.execute("""select f.quarter, d.published from docs.flag_documents f
        join docs.documents d using (doc_id) where rank = 1""").fetchall())
    assert top == {"2025-Q4": date(2025, 9, 5), "2026-Q1": date(2025, 12, 19)}
    # Off-topic and old notices aren't opened; a dental notice is opened but not kept.
    assert not any("parking" in h or "old-drug" in h for h in hits)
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
    pages[url] = 200, page("Pharmacy update", "Coverage of GLP-1 drugs for weight loss returns.", extra="new menu")
    con.execute(LONG_AGO)
    assert go(con, tmp_path, root)["saved"] == 0
    pages[url] = 200, page("Pharmacy update", "Correction: GLP-1 drugs for weight loss return in March.")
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
    pages["/blog/a"] = 200, page("Drug coverage", "Zepbound is covered.")
    go(con, tmp_path, root)
    assert con.execute("select published from docs.documents where url like '%/a'").fetchone() == (date(2025, 9, 14),)
    assert con.execute("select count(*) from docs.links where url like '%/b'").fetchone() == (0,)


def test_drug_lists_are_searchable_but_never_explain_a_flag(con, tmp_path, site):
    root, pages, _ = site
    pages["/lists"] = 200, '<main><a href="/files/PDL10012025.html">Preferred Drug List - 10/01/2025</a></main>'
    pages["/files/PDL10012025.html"] = 200, page("Preferred Drug List", "GLP-1: Trulicity PREFERRED, Wegovy NON_PREFERRED.")
    sources = {"since": "2025-01-01", "watch": [
        {"state": "NC", "url": root + "/lists", "link": r"(?i)pdl[^/]*\.html$", "reference": True}]}
    assert documents.collect(con, tmp_path, sources, suffix="127.0.0.1", delay=0) == {"saved": 1, "total": 1}
    assert con.execute("select count(*) from docs.flag_documents").fetchone() == (0,)
    hit = documents.search_documents(con, ["Trulicity", "preferred"], state="NC")[0]
    assert hit["is_reference"] and hit["published"] == date(2025, 10, 1)


def test_unofficial_site_is_rejected(con, tmp_path):
    sources = {"since": "2025-01-01", "watch": [{"state": "NC", "url": "https://example.com/news", "link": "."}]}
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
    ("No date here", None)])
def test_dates(text, expected):
    assert documents.find_date(text) == expected
