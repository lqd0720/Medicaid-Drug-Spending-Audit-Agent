"""Step 7: collect official notices that may explain the flags.

sources.json lists the state's official notice pages. Each run reads those pages, opens the
new notices and keeps the ones about drugs or pharmacies. Nothing is picked by hand.
Only .gov sites are used, robots.txt is respected, and a site that refuses scripts
is reported, never worked around.
"""
import hashlib
import io
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import pypdf
import requests
from bs4 import BeautifulSoup

from .config import FOCUS_STATE

SOURCES = Path(__file__).with_name("sources.json")
USER_AGENT = "medicaid-notice-reader/1.0 (research script)"
RECHECK_DAYS = 7
MIN_TEXT = 200  # fewer characters than this means we didn't get the real document

# A notice is kept if it is about medicines or pharmacies, whichever drug it names.
RELEVANT = re.compile(
    r"pharmac|prescription|medications?\b|preferred drug|prior (?:authorization|approval)"
    r"|(?:covered|outpatient|high[- ]cost|specialty) drugs?|drug (?:coverage|costs?|prices?|rebates?)", re.I)
# A notice about how claims are sent, paid or approved can affect every drug without naming one. Only the
# title is checked: the text of almost every notice mentions managed care in passing.
STATEWIDE = re.compile(
    r"\boutage\b|managed care|\bMCOs?\b|HealthChoice|claims? (?:submi|process|edit)"
    r"|pharmacy (?:billing|prior auth|benefit)|updated preferred drug list|formulary", re.I)
MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
DATES = re.compile(
    rf"\b(?P<m>{MONTHS}|(?:Jan|Feb|Mar|Apr|Aug|Sept?|Oct|Nov|Dec)\.) (?P<d>\d{{1,2}}), (?P<y>20\d\d)\b"
    r"|\b(?P<m2>\d{1,2})/(?P<d2>\d{1,2})/(?P<y2>20\d\d)\b")


class Refused(Exception):
    """The site doesn't allow scripts, or didn't return the real document."""


# ---------- reading files ----------

def clean(text: str) -> str:
    text = re.sub(r"[\u2010-\u2015\u2212]", "-", text).replace("\u00ad", "").replace("\u00a0", " ")
    return re.sub(r"[ \t]*\n\s*", "\n", re.sub(r"[ \t]+", " ", text)).strip()


def read_pdf(body: bytes) -> list[str]:
    return [clean(p.extract_text() or "") for p in pypdf.PdfReader(io.BytesIO(body)).pages]


def read_html(body: bytes) -> list[str]:
    soup = BeautifulSoup(body, "html.parser")
    main = soup.find("main") or soup.body or soup
    # Some sites put their menus inside <main>. A single article is then the notice itself.
    if len(articles := main.find_all("article")) == 1:
        main = articles[0]
    for tag in main(["script", "style", "nav", "header", "footer", "aside", "form"]):
        tag.decompose()
    return [clean(main.get_text("\n"))]


def is_pdf(body: bytes) -> bool:
    return body[:1024].lstrip().startswith(b"%PDF")


def read_document(body: bytes) -> list[str]:
    pages = read_pdf(body) if is_pdf(body) else read_html(body)
    if sum(map(len, pages)) < MIN_TEXT:
        raise Refused("no readable text; the site may block scripts, or the PDF is a scan")
    return pages


def find_date(*places: str) -> date | None:
    """The first full date in a web address or text, trying each place in turn."""
    for text in places:
        text = " ".join(text.split())
        try:
            if m := re.search(r"/(20\d\d)/(\d\d)/(\d\d)/|_(20\d\d)(\d\d)(\d\d)\.pdf$|/(20\d\d)(\d\d)(\d\d)[^/\d][^/]*$", text):
                return date(*(int(x) for x in m.groups() if x))
            for m in DATES.finditer(text):
                if re.search(r"effective( date)?:? $", text[:m.start()], re.I):
                    continue  # when a change starts, not when the notice came out
                if m["y"]:
                    month = [x[:3] for x in MONTHS.split("|")].index(m["m"][:3]) + 1
                    return date(int(m["y"]), month, int(m["d"]))
                return date(int(m["y2"]), int(m["m2"]), int(m["d2"]))
        except ValueError:
            continue
    return None


# ---------- visiting sites ----------

class Site:
    """One website: one request at a time, with a pause, following robots.txt."""

    def __init__(self, root: str, suffix: str, delay: float):
        self.suffix, self.delay, self.last = suffix, delay, 0.0
        self.http = requests.Session()
        self.http.headers["User-Agent"] = USER_AGENT
        self.robots = RobotFileParser()
        r = self.http.get(root + "/robots.txt", timeout=(10, 20))
        if r.status_code in (401, 403):
            raise Refused("the site refuses scripts")
        self.robots.parse(r.text.splitlines() if r.ok else [])

    def get(self, url: str) -> bytes:
        if not self.robots.can_fetch(USER_AGENT, url):
            raise Refused("robots.txt asks scripts not to open this page")
        for attempt in range(3):
            time.sleep(max(0.0, self.last + self.delay * (1 + 2 * attempt) - time.time()))
            try:
                r = self.http.get(url, timeout=(10, 30))
                break
            except (requests.ConnectionError, requests.Timeout):  # e.g. the computer slept
                if attempt == 2:
                    raise
            finally:
                self.last = time.time()
        if not (urlsplit(r.url).hostname or "").endswith(self.suffix):
            raise Refused("redirected away from the official site")
        if r.status_code in (401, 403, 429):
            raise Refused(f"the site refuses scripts ({r.status_code})")
        r.raise_for_status()
        return r.content


def table_links(site: Site, page_url: str, soup: BeautifulSoup) -> list[tuple[str, str, tuple]]:
    """(address, title, where to find the date) from Illinois tables that load their rows from a data file on the same site."""
    out = []
    for table in soup.select("[data-cf-table-api]"):
        try:
            rows = json.loads(site.get(urljoin(page_url, table["data-cf-table-api"])))["data"]
            for _, day, (_, path, *_), title, *_ in rows:
                # The data file gives the site's internal address; the public one is shorter.
                out.append((re.sub(r"^/content/soi/\w+/en/", "/", path), title, (day,)))
        except (ValueError, KeyError, TypeError) as e:
            raise Refused("the notice table can't be read; its format may have changed") from e
    return out


def list_links(site: Site, source: dict, known: set[str], since: date) -> list[dict]:
    """New notices on a state's list, stopping at the first page with nothing new."""
    since = date.fromisoformat(source["since"]) if "since" in source else since
    found: dict[str, dict] = {}
    for page in range(source.get("max_pages", 1)):
        page_url = source["url"].format(page=page)
        soup = BeautifulSoup(site.get(page_url), "html.parser")
        links, rows = {}, table_links(site, page_url, soup)
        for a in (soup.find("main") or soup).find_all("a", href=True):
            row = a.find_parent(["tr", "li", "p"])  # the date is often beside the link, not in it
            beside = row.get_text(" ") if row and len(row.find_all("a")) <= 3 else ""
            rows.append((a["href"], a.get_text(" "), (urljoin(page_url, a["href"]), a.get_text(" "), beside)))
        for href, title, dated in rows:
            parts = urlsplit(urljoin(page_url, href))
            if parts.netloc != urlsplit(page_url).netloc or not re.search(source["link"], parts.path):
                continue
            title = " ".join(title.split())
            url = parts._replace(query="", fragment="").geturl()
            if title:
                links.setdefault(url, {"url": url, "title": title, "published": find_date(*dated)})
        if page == 0 and not links:
            raise Refused("no notices found on the list page; its layout may have changed")
        new = {u: x for u, x in links.items() if u not in known and u not in found}
        found |= {u: x for u, x in new.items() if (x["published"] or since) >= since}
        dates = [x["published"] for x in links.values()]
        if not new or (all(dates) and max(dates) < since):
            break
    return list(found.values())


def visit(root: str, work: list[tuple], known: set[str], since: date, suffix: str, delay: float) -> list[dict]:
    """Do all the work for one website. Returns what happened; writes nothing."""
    out = []
    try:
        site = Site(root, suffix, delay)
    except (Refused, requests.RequestException) as e:
        why = str(e) if isinstance(e, Refused) else f"could not connect ({type(e).__name__})"
        return [{"kind": k, "state": s["state"], "url": s["url"], "error": why} for k, s in work]

    for kind, source in work:
        notices = [source]
        if kind == "list":
            result = {"kind": "list", "state": source["state"], "url": source["url"]}
            try:
                notices = list_links(site, source, known, since)
                out.append(result | {"new_links": len(notices)})
            except (Refused, requests.RequestException) as e:
                out.append(result | {"error": str(e)[:200]})
                continue
        for notice in notices:
            item = {"kind": "notice", "state": source["state"], **notice}
            try:
                body = site.get(item["url"])
                out.append(item | {"body": body, "pages": read_document(body)})
            except (Refused, requests.RequestException, pypdf.errors.PyPdfError) as e:
                out.append(item | {"error": str(e)[:200]})
    return out


# ---------- the library ----------

def create_tables(con) -> None:
    con.execute("create schema if not exists docs")
    con.execute("""create table if not exists docs.documents (
        doc_id varchar primary key, state varchar, title varchar, url varchar, published date,
        path varchar, text_sha256 varchar, fetched_at timestamptz, is_current boolean)""")
    con.execute("create table if not exists docs.pages (doc_id varchar, page integer, text varchar)")
    con.execute("""create table if not exists docs.links (
        url varchar primary key, state varchar, title varchar, published date,
        status varchar, detail varchar, checked_at timestamptz)""")
    con.execute("""create table if not exists docs.watched_pages (
        url varchar primary key, state varchar, status varchar, detail varchar, checked_at timestamptz)""")


def save(con, data_dir: Path, item: dict, now: datetime) -> str:
    """Store one document if it is about medicines or affects the whole state. Returns what happened."""
    text = "\n".join(item["pages"])
    if not (RELEVANT.search(f"{item['title']}\n{text}") or STATEWIDE.search(item["title"])):
        return "not relevant"
    # Web pages change in small ways on every visit, so a version is its text, not its bytes.
    sha = hashlib.sha256(text.encode()).hexdigest()
    doc_id = hashlib.sha256(f"{item['url']}\n{sha}".encode()).hexdigest()[:12]
    if con.execute("select 1 from docs.documents where doc_id = ?", [doc_id]).fetchone():
        con.execute("update docs.documents set is_current = (doc_id = ?) where url = ?", [doc_id, item["url"]])
        return "unchanged"

    ext = "pdf" if is_pdf(item["body"]) else "html"
    file = data_dir / "documents" / item["state"] / f"{doc_id}.{ext}"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(item["body"])
    published = item.get("published") or find_date(item["pages"][0][:1500])
    con.execute("begin")
    con.execute("update docs.documents set is_current = false where url = ?", [item["url"]])
    con.execute("insert into docs.documents values (?, ?, ?, ?, ?, ?, ?, ?, true)",
                [doc_id, item["state"], item["title"], item["url"], published,
                 str(file.relative_to(data_dir)), sha, now])
    con.executemany("insert into docs.pages values (?, ?, ?)",
                    [[doc_id, i, t] for i, t in enumerate(item["pages"], 1)])
    con.execute("commit")
    return "saved"


def match_flags(con) -> None:
    """Link each flagged number to notices from its state and time that name the drug.

    Notices that affect every drug are linked to the state as a whole, with no drug name.
    """
    con.execute(r"""
        create or replace table docs.flag_documents as
        with flagged as (select distinct state, drug, quarter_start, quarter from main.flags),
        texts as (
            select d.doc_id, d.state, d.published, lower(d.title) as title,
                   lower(string_agg(p.text, ' ' order by p.page)) as body
            from docs.documents d join docs.pages p using (doc_id)
            where d.is_current group by all
        ),
        scored as (
            select f.*, t.doc_id,
                20 * contains(t.title, lower(f.drug))::int
                    + least(10, len(string_split(t.body, lower(f.drug))) - 1)
                    -- notices from around the start of a quarter explain it best: older ones are stale,
                    -- and later ones can't be the cause of a change that had already happened
                    + 15 * (t.published between f.quarter_start - interval 90 day
                                            and f.quarter_start + interval 45 day)::int as score
            from flagged f
            join texts t on t.state = f.state
                -- notices come out before a change, so look back two quarters
                and t.published between f.quarter_start - interval 6 month
                                    and f.quarter_start + interval 3 month - interval 1 day
                and contains(t.body, lower(f.drug))
                and regexp_matches(t.body, '\b' || regexp_escape(lower(f.drug)) || '\b')
        )
        select *, row_number() over (partition by state, drug, quarter_start order by score desc, doc_id) as rank
        from scored""")
    statewide = [doc_id for doc_id, title in con.execute(
        "select doc_id, title from docs.documents where is_current").fetchall() if STATEWIDE.search(title)]
    con.execute("""
        insert into docs.flag_documents
        select f.state, null, f.quarter_start, f.quarter, d.doc_id, 0,
            row_number() over (partition by f.state, f.quarter_start order by d.published desc, d.doc_id)
        from (select distinct state, quarter_start, quarter from main.flags) f
        join docs.documents d on d.state = f.state and d.doc_id in (select unnest(?::varchar[]))
            and d.published between f.quarter_start - interval 6 month
                                and f.quarter_start + interval 3 month - interval 1 day""", [statewide])


def search_documents(con, words: list[str], state: str | None = None,
                     start: date | None = None, end: date | None = None, limit: int = 5) -> list[dict]:
    """Pages that contain the most of these words. This is the agent's search tool."""
    rows = con.execute(r"""
        with hits as (
            select p.doc_id, p.page, p.text,
                len(list_filter(?::varchar[], lambda w: contains(lower(p.text), lower(w)))) as matched,
                list_sum(list_transform(?::varchar[], lambda w:
                    least(5, len(string_split(lower(p.text), lower(w))) - 1))) as mentions
            from docs.pages p)
        select d.doc_id, d.state, d.title, d.published, d.url, h.page, h.text
        from hits h join docs.documents d using (doc_id)
        where d.is_current and h.matched > 0
            and (?::varchar is null or d.state = ?)
            and (?::date is null or d.published >= ?) and (?::date is null or d.published <= ?)
        order by h.matched desc, h.mentions desc, d.published desc, h.page limit ?""",
        [words, words, state, state, start, start, end, end, limit]).fetchall()
    keys = ("doc_id", "state", "title", "published", "url", "page", "text")
    return [dict(zip(keys, r)) for r in rows]


def collect(con, data_dir: Path, sources: dict | None = None, suffix: str = ".gov", delay: float = 1.0) -> dict:
    """Read every notice page, save what's relevant and match it to the flags."""
    sources = sources or json.loads(SOURCES.read_text())
    now, since = datetime.now(timezone.utc), date.fromisoformat(sources["since"])
    create_tables(con)

    # Retry failures every run. Check saved notices for changes once a week.
    seen = con.execute("select url, state, title, published, status, checked_at from docs.links").fetchall()
    due = now - timedelta(days=RECHECK_DAYS)
    work = [("list", w) for w in sources["notices"]]
    work += [("notice", {"url": u, "state": st, "title": t, "published": p}) for u, st, t, p, status, at in seen
             if status == "failed" or (status == "saved" and at <= due)
             or (status == "not relevant" and STATEWIDE.search(t))]  # turned away before this rule existed

    by_site: dict[str, list] = {}
    for kind, s in work:
        parts = urlsplit(s["url"])
        if not (parts.hostname or "").endswith(suffix):
            raise ValueError(f"{s['url']} is not an official {suffix} site")
        by_site.setdefault(f"{parts.scheme}://{parts.netloc}", []).append((kind, s))
    known = {row[0] for row in seen}
    saved = 0
    con.execute("delete from docs.watched_pages")
    with ThreadPoolExecutor(12) as pool:
        jobs = [pool.submit(visit, root, w, known, since, suffix, delay) for root, w in by_site.items()]
        for job in as_completed(jobs):  # save each site as it finishes
            for item in job.result():
                if item["kind"] == "list":
                    con.execute("insert into docs.watched_pages values (?, ?, ?, ?, ?)",
                                [item["url"], item["state"], "failed" if "error" in item else "ok",
                                 item.get("error") or f"{item['new_links']} new links", now])
                    continue
                status = "failed"
                if "pages" in item:
                    outcome = save(con, data_dir, item, now)
                    saved += outcome == "saved"
                    status = "not relevant" if outcome == "not relevant" else "saved"
                con.execute("insert or replace into docs.links values (?, ?, ?, ?, ?, ?, ?)",
                            [item["url"], item["state"], item["title"], item.get("published"), status,
                             item.get("error"), now])
    match_flags(con)
    return {"saved": saved, "total": con.execute(
        "select count(*) from docs.documents where is_current").fetchone()[0]}


def report(con, state: str = FOCUS_STATE) -> None:
    """Say plainly what the library covers and what it doesn't."""
    quarter, held, explained = con.execute("""
        select s.quarter, count(*), count(*) filter (exists (
            select 1 from docs.flag_documents d
            where d.state = s.state and d.drug = s.drug and d.quarter_start = s.quarter_start))
        from main.number_status s
        where s.state = ? and s.status = 'held' group by 1 order by 1 desc limit 1""", [state]).fetchone() or ("", 0, 0)
    print(f"  {state} {quarter}: {held} numbers held; {explained} have a notice that may explain them")
    print("  Notices that affect every drug: " + str(con.execute("""select count(*) from docs.flag_documents
        where drug is null and state = ? and quarter = ?""", [state, quarter]).fetchone()[0]))
    for state, detail in con.execute(
            "select state, detail from docs.watched_pages where status = 'failed' order by 1").fetchall():
        print(f"  {state} list failed: {detail}")
    failed = con.execute("select state, count(*) from docs.links where status = 'failed' group by 1 order by 1").fetchall()
    if failed:
        print("  Notices that couldn't be read (retried next run): " + ", ".join(f"{s} {n}" for s, n in failed))
