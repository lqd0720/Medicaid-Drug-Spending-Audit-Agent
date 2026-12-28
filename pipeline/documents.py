"""Step 7: collect official notices that may explain the flags.

sources.json lists each state's official notice pages. Each run reads those pages,
opens the new notices and keeps the ones about GLP-1 drugs. Nothing is picked by hand.
Pages marked "reference" hold drug lists. They can be searched, but they name every drug,
so they are never counted as an explanation for a flag.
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

SOURCES = Path(__file__).with_name("sources.json")
USER_AGENT = "medicaid-notice-reader/1.0 (research script)"
RECHECK_DAYS = 7
MIN_TEXT = 200  # fewer characters than this means we didn't get the real document

# Notices often leave out brand names, so the class and its use count too.
RELEVANT = re.compile(
    r"glp-?\s?1|wegovy|zepbound|saxenda|ozempic|mounjaro|rybelsus|trulicity|victoza|foundayo"
    r"|semaglutide|tirzepatide|liraglutide|dulaglutide|orforglipron"
    r"|anti-?obesity|obesity (?:treatment|medic|drug)|weight[- ](?:loss|management|control)", re.I)
# Which links on a bulletin page are worth opening. The text decides whether to keep them.
WORTH_OPENING = re.compile(
    RELEVANT.pattern + r"|pharmac|drug|prescri|medication|coverage|covered|benefit|budget", re.I)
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
    main = soup.find("main") or soup.find("article") or soup.body or soup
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
            if m := re.search(r"/(20\d\d)/(\d\d)/(\d\d)/|_(20\d\d)(\d\d)(\d\d)\.pdf$", text):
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


def list_links(site: Site, source: dict, known: set[str], since: date) -> list[dict]:
    """New notices on a state's list, stopping at the first page with nothing new."""
    found: dict[str, dict] = {}
    for page in range(source.get("max_pages", 1)):
        page_url = source["url"].format(page=page)
        soup = BeautifulSoup(site.get(page_url), "html.parser")
        links = {}
        for a in (soup.find("main") or soup).find_all("a", href=True):
            parts = urlsplit(urljoin(page_url, a["href"]))
            if parts.netloc != urlsplit(page_url).netloc or not re.search(source["link"], parts.path):
                continue
            title = " ".join(a.get_text(" ").split())
            row = a.find_parent(["tr", "li", "p"])  # the date is often beside the link, not in it
            beside = row.get_text(" ") if row and len(row.find_all("a")) <= 3 else ""
            url = parts._replace(query="", fragment="").geturl()
            if title:
                links.setdefault(url, {"url": url, "title": title, "published": find_date(url, title, beside)})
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
            if not WORTH_OPENING.search(f"{item['title']} {item['url']}"):
                out.append(item | {"skipped": "title not about drugs or coverage"})
                continue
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
    con.execute("alter table docs.documents add column if not exists is_reference boolean default false")
    con.execute("create table if not exists docs.pages (doc_id varchar, page integer, text varchar)")
    con.execute("""create table if not exists docs.links (
        url varchar primary key, state varchar, title varchar, published date,
        status varchar, detail varchar, checked_at timestamptz)""")
    con.execute("""create table if not exists docs.watched_pages (
        url varchar primary key, state varchar, status varchar, detail varchar, checked_at timestamptz)""")


def is_reference(url: str, sources: dict) -> bool:
    """Did this document come from a list page marked as reference?"""
    at = urlsplit(url)
    return any(s.get("reference") and at.netloc == urlsplit(s["url"]).netloc and re.search(s["link"], at.path)
               for s in sources["watch"])


def save(con, data_dir: Path, item: dict, now: datetime, reference: bool = False) -> str:
    """Store one document if it is about GLP-1 drugs. Returns what happened."""
    text = "\n".join(item["pages"])
    if not RELEVANT.search(f"{item['title']}\n{text}"):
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
    con.execute("insert into docs.documents values (?, ?, ?, ?, ?, ?, ?, ?, true, ?)",
                [doc_id, item["state"], item["title"], item["url"], published,
                 str(file.relative_to(data_dir)), sha, now, reference])
    con.executemany("insert into docs.pages values (?, ?, ?)",
                    [[doc_id, i, t] for i, t in enumerate(item["pages"], 1)])
    con.execute("commit")
    return "saved"


def match_flags(con) -> None:
    """Link each flagged number to documents from its state and time that could explain it."""
    con.execute(r"""
        create or replace table docs.flag_documents as
        with flagged as (
            select distinct f.state, f.drug, f.quarter_start, f.quarter, g.brand, g.ingredient, g.primary_use
            from main.flags f join main.glp1_drugs g using (drug)
        ),
        texts as (
            select d.*, string_agg(p.text, ' ' order by p.page) as body
            from docs.documents d join docs.pages p using (doc_id)
            where d.is_current and not d.is_reference group by all
        ),
        scored as (
            select f.state, f.drug, f.quarter_start, f.quarter, t.doc_id,
                max(20 * regexp_matches(t.title || ' ' || left(t.body, 400), '(?i)glp-?\s?1|obesity|weight|' || f.brand)::int
                    + 10 * contains(lower(t.body), lower(f.brand))::int
                    + 5 * contains(lower(t.body), split_part(f.ingredient, ' ', 1))::int
                    + 5 * (f.primary_use = 'weight loss' and regexp_matches(t.body, '(?i)obesity|weight'))::int
                    + least(10, len(regexp_extract_all(t.body, '(?i)glp-?\s?1')))) as relevance,
                any_value(t.published) as published
            from flagged f
            join texts t on t.state = f.state
                -- notices come out before a change, so look back two quarters
                and t.published between f.quarter_start - interval 6 month
                                    and f.quarter_start + interval 3 month - interval 1 day
            group by all
        )
        select state, drug, quarter_start, quarter, doc_id,
            -- notices from around the start of a quarter explain it best: older ones are stale,
            -- and later ones can't be the cause of a change that had already happened
            relevance + 15 * (published between quarter_start - interval 90 day
                                            and quarter_start + interval 45 day)::int as score,
            row_number() over (partition by state, drug, quarter_start order by score desc, doc_id) as rank
        from scored where relevance >= 6""")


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
        select d.doc_id, d.state, d.title, d.published, d.url, h.page, h.text, d.is_reference
        from hits h join docs.documents d using (doc_id)
        where d.is_current and h.matched > 0
            and (?::varchar is null or d.state = ?)
            and (?::date is null or d.published >= ?) and (?::date is null or d.published <= ?)
        order by h.matched desc, h.mentions desc, d.published desc, h.page limit ?""",
        [words, words, state, state, start, start, end, end, limit]).fetchall()
    keys = ("doc_id", "state", "title", "published", "url", "page", "text", "is_reference")
    return [dict(zip(keys, r)) for r in rows]


def collect(con, data_dir: Path, sources: dict | None = None, suffix: str = ".gov", delay: float = 1.0) -> dict:
    """Read every state's list, save what's relevant and match it to the flags."""
    sources = sources or json.loads(SOURCES.read_text())
    now, since = datetime.now(timezone.utc), date.fromisoformat(sources["since"])
    create_tables(con)

    # Retry failures every run. Check saved notices for changes once a week.
    seen = con.execute("select url, state, title, published, status, checked_at from docs.links").fetchall()
    due = now - timedelta(days=RECHECK_DAYS)
    work = [("list", w) for w in sources["watch"]]
    work += [("notice", {"url": u, "state": st, "title": t, "published": p}) for u, st, t, p, status, at in seen
             if status == "failed" or (status == "saved" and at <= due)]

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
                status = "failed" if "error" in item else "skipped"
                if "pages" in item:
                    outcome = save(con, data_dir, item, now, is_reference(item["url"], sources))
                    saved += outcome == "saved"
                    status = "not relevant" if outcome == "not relevant" else "saved"
                con.execute("insert or replace into docs.links values (?, ?, ?, ?, ?, ?, ?)",
                            [item["url"], item["state"], item["title"], item.get("published"), status,
                             item.get("error") or item.get("skipped"), now])
    match_flags(con)
    return {"saved": saved, "total": con.execute(
        "select count(*) from docs.documents where is_current").fetchone()[0]}


def report(con) -> None:
    """Say plainly what the library covers and what it doesn't."""
    latest = con.execute("select max(quarter) from main.number_status").fetchone()[0]
    rows = con.execute("""
        select f.state, bool_or(w.status = 'ok'), count(d.doc_id) > 0 from main.flags f
        left join docs.watched_pages w using (state)
        left join docs.flag_documents d using (state, drug, quarter_start)
        where f.quarter = ? group by 1 order by 1""", [latest]).fetchall()
    print(f"  {latest}: {len(rows)} states have flags; {sum(bool(r[1]) for r in rows)} are watched; "
          f"{sum(r[2] for r in rows)} have a notice that may explain one")
    print(f"  Not watched: {' '.join(r[0] for r in rows if not r[1])}")
    for state, detail in con.execute(
            "select state, detail from docs.watched_pages where status = 'failed' order by 1").fetchall():
        print(f"  {state} list failed: {detail}")
    failed = con.execute("select state, count(*) from docs.links where status = 'failed' group by 1 order by 1").fetchall()
    if failed:
        print("  Notices that couldn't be read (retried next run): " + ", ".join(f"{s} {n}" for s, n in failed))
