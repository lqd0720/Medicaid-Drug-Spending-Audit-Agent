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


def go(con, tmp_path, root, links=()):
    sources = {"since": "2025-01-01", "links": list(links), "watch": [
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
    pages["/robots.txt"] = 200, "User-agent: *\nDisallow: /private/"
    pages["/fake.pdf"] = 200, "<html>blocked</html>"
    pages["/broken.pdf"] = 200, b"%PDF-1.4 this is not a real pdf"
    pages["/refused.pdf"] = 403, ""
    links = [{"state": "NH", "url": root + p} for p in ("/fake.pdf", "/broken.pdf", "/refused.pdf", "/private/x.pdf")]
    assert go(con, tmp_path, root, links)["total"] == 2
    failed = dict(con.execute("select url, detail from docs.links where status = 'failed'").fetchall())
    assert set(failed) == {x["url"] for x in links}
    assert "no readable text" in failed[root + "/fake.pdf"]
    assert "robots.txt" in failed[root + "/private/x.pdf"]
    assert "/private/x.pdf" not in hits


def test_file_saved_by_hand(con, tmp_path, site):
    folder = tmp_path / "documents" / "by_hand"
    folder.mkdir(parents=True)
    (folder / "NH_2025-10-09_GLP-1_coverage.html").write_text(page("Notice", "Wegovy is no longer covered."))
    go(con, tmp_path, site[0])
    assert con.execute("select title, published from docs.documents where state = 'NH'").fetchone() == (
        "GLP-1 coverage", date(2025, 10, 9))


def test_unofficial_site_is_rejected(con, tmp_path):
    sources = {"since": "2025-01-01", "watch": [], "links": [{"state": "NC", "url": "https://example.com/notice.pdf"}]}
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
    ("No date here", None)])
def test_dates(text, expected):
    assert documents.find_date("https://x.gov/a.pdf", [text]) == expected
