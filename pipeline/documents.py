"""Step 7: collect official notices that may explain the flags.

Two kinds of source, listed in sources.json:
  watch  bulletin pages that list new notices; every new link is checked
  links  notices on sites whose lists a script can't read, added one at a time

Files can also be saved by hand as data/documents/by_hand/NH_2025-10-09_title.pdf.
Only official .gov sites are used. robots.txt is respected, and a site that
refuses scripts is put on the save-by-hand list, never worked around.
"""
import hashlib
import io
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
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


def read_pdf(body: bytes) -> tuple[str | None, list[str]]:
    reader = pypdf.PdfReader(io.BytesIO(body))
    return None, [clean(p.extract_text() or "") for p in reader.pages]


def read_html(body: bytes) -> tuple[str | None, list[str]]:
    soup = BeautifulSoup(body, "html.parser")
    heading = soup.find("h1") or soup.title
    title = clean(heading.get_text(" ")) if heading else None
    main = soup.find("main") or soup.find("article") or soup.body or soup
    for tag in main(["script", "style", "nav", "header", "footer", "aside", "form"]):
        tag.decompose()
    return title, [clean(main.get_text("\n"))]


def read_document(body: bytes) -> tuple[str | None, list[str]]:
    title, pages = read_pdf(body) if body[:1024].lstrip().startswith(b"%PDF") else read_html(body)
    if sum(map(len, pages)) < MIN_TEXT:
        raise Refused("no readable text; the site may block scripts, or the PDF is a scan")
    return title, pages


def find_date(url: str, pages: list[str]) -> date | None:
    """Publication date: from the web address if it has one, else the first date near the top."""
    try:
        if m := re.search(r"/(20\d\d)/(\d\d)/(\d\d)/", url):
            return date(*map(int, m.groups()))
        top = " ".join(pages[0][:1500].split())
        for m in DATES.finditer(top):
            if re.search(r"effective( date)?:? $", top[:m.start()], re.I):
                continue  # when a change starts, not when the notice came out
            if m["y"]:
                month = [x[:3] for x in MONTHS.split("|")].index(m["m"][:3]) + 1
                return date(int(m["y"]), month, int(m["d"]))
            return date(int(m["y2"]), int(m["m2"]), int(m["d2"]))
    except ValueError:
        pass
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


def list_links(site: Site, source: dict, known: set[str], since: date) -> dict[str, str]:
    """New links on a bulletin page, newest first, stopping at the first page with nothing new."""
    found: dict[str, str] = {}
    for page in range(source["max_pages"]):
        page_url = source["url"].format(page=page)
        soup = BeautifulSoup(site.get(page_url), "html.parser")
        links = {}
        for a in (soup.find("main") or soup).find_all("a", href=True):
            parts = urlsplit(urljoin(page_url, a["href"]))
            if re.search(source["link"], parts.path) and a.get_text(strip=True):
                links.setdefault(parts._replace(query="", fragment="").geturl(), clean(a.get_text(" ")))
        if page == 0 and not links:
            raise Refused("no notices found on the list page; its layout may have changed")
        dates = [find_date(u, [""]) for u in links]
        new = {u: t for u, t in links.items() if u not in known and u not in found}
        found |= {u: t for u, t in new.items() if (find_date(u, [""]) or since) >= since}
        if not new or (all(dates) and dates and max(dates) < since):
            break
    return found


def visit(root: str, work: list[tuple], known: set[str], since: date, suffix: str, delay: float) -> list[dict]:
    """Do all the work for one website. Returns what happened; writes nothing."""
    out = []
    try:
        site = Site(root, suffix, delay)
    except (Refused, requests.RequestException) as e:
        why = str(e) if isinstance(e, Refused) else f"could not connect ({type(e).__name__})"
        return [{"kind": k, "state": s["state"], "url": s["url"], "error": why} for k, s in work]

    for kind, source in work:
        targets = {source["url"]: source.get("title")}
        if kind == "watch":
            try:
                targets = list_links(site, source, known, since)
                out.append({"kind": "watch", "state": source["state"], "url": source["url"],
                            "new_links": len(targets)})
            except (Refused, requests.RequestException) as e:
                out.append({"kind": "watch", "state": source["state"], "url": source["url"], "error": str(e)})
                continue
        for url, title in targets.items():
            item = {"kind": "link", "state": source["state"], "url": url, "title": title, "found_by": kind}
            if kind == "watch" and not WORTH_OPENING.search(f"{title} {url}"):
                out.append(item | {"skipped": "title not about drugs or coverage"})
                continue
            try:
                body = site.get(url)
                found_title, pages = read_document(body)
                out.append(item | {"title": title or found_title, "body": body, "pages": pages,
                                   "published": source.get("published")})
            except (Refused, requests.RequestException, pypdf.errors.PyPdfError) as e:
                out.append(item | {"error": str(e)[:200]})
    return out


# ---------- the library ----------

def create_tables(con) -> None:
    con.execute("create schema if not exists docs")
    con.execute("""create table if not exists docs.documents (
        doc_id varchar primary key, state varchar, title varchar, url varchar, published date,
        found_by varchar, path varchar, text_sha256 varchar, fetched_at timestamptz, is_current boolean)""")
    con.execute("create table if not exists docs.pages (doc_id varchar, page integer, text varchar)")
    con.execute("""create table if not exists docs.links (
        url varchar primary key, state varchar, title varchar, found_by varchar,
        status varchar, detail varchar, checked_at timestamptz)""")
    con.execute("""create table if not exists docs.watched_pages (
        url varchar primary key, state varchar, status varchar, detail varchar, checked_at timestamptz)""")


def save(con, data_dir: Path, item: dict, now: datetime) -> str:
    """Store one document if it is about GLP-1 drugs. Returns what happened."""
    text = "\n".join(item["pages"])
    if not RELEVANT.search(f"{item['title'] or ''}\n{text}"):
        return "not relevant"
    # Web pages change in small ways on every visit, so a version is its text, not its bytes.
    sha = hashlib.sha256(text.encode()).hexdigest()
    doc_id = hashlib.sha256(f"{item['url']}\n{sha}".encode()).hexdigest()[:12]
    if con.execute("select 1 from docs.documents where doc_id = ?", [doc_id]).fetchone():
        con.execute("update docs.documents set is_current = (doc_id = ?) where url = ?", [doc_id, item["url"]])
        return "unchanged"

    path = item.get("path")
    if not path:
        ext = "pdf" if item["body"][:1024].lstrip().startswith(b"%PDF") else "html"
        file = data_dir / "documents" / item["state"] / f"{doc_id}.{ext}"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(item["body"])
        path = str(file.relative_to(data_dir))
    published = item.get("published") or find_date(item["url"], item["pages"])
    title = " ".join((item["title"] or item["pages"][0]).split())[:120]
    con.execute("begin")
    con.execute("update docs.documents set is_current = false where url = ?", [item["url"]])
    con.execute("insert into docs.documents values (?, ?, ?, ?, ?, ?, ?, ?, ?, true)",
                [doc_id, item["state"], title, item["url"], published, item["found_by"], path, sha, now])
    con.executemany("insert into docs.pages values (?, ?, ?)",
                    [[doc_id, i, t] for i, t in enumerate(item["pages"], 1)])
    con.execute("commit")
    return "saved"


def read_by_hand(con, data_dir: Path, now: datetime) -> int:
    """Add files a person saved, named STATE_YYYY-MM-DD_title.pdf (or .html)."""
    folder = data_dir / "documents" / "by_hand"
    folder.mkdir(parents=True, exist_ok=True)
    saved = 0
    for file in sorted(folder.iterdir()):
        m = re.fullmatch(r"([A-Z]{2})_(20\d\d-\d\d-\d\d)_(.+)\.(pdf|html?)", file.name)
        if not m:
            if not file.name.startswith("."):
                print(f"  {file.name}: rename it like NH_2025-10-09_title.pdf")
            continue
        try:
            _, pages = read_document(file.read_bytes())
        except (Refused, pypdf.errors.PyPdfError) as e:
            print(f"  {file.name}: {e}")
            continue
        path = str(file.relative_to(data_dir))
        saved += "saved" == save(con, data_dir, {
            "state": m[1], "published": m[2], "title": m[3].replace("_", " "), "url": path,
            "path": path, "pages": pages, "found_by": "by hand"}, now)
    return saved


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
            where d.is_current group by all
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
    """Visit every source, save what's relevant and match it to the flags."""
    sources = sources or json.loads(SOURCES.read_text())
    now, since = datetime.now(timezone.utc), date.fromisoformat(sources["since"])
    create_tables(con)

    # A finished link is left alone for a week, then checked again for changes. Failures are retried.
    seen = con.execute("select url, status, checked_at, state, title, found_by from docs.links").fetchall()
    fresh = {u for u, s, at, *_ in seen if s != "failed" and at > now - timedelta(days=RECHECK_DAYS)}
    listed = {x["url"] for x in sources["links"]}
    work = [("watch", w) for w in sources["watch"]]
    work += [("link", x) for x in sources["links"] if x["url"] not in fresh]
    work += [("link", {"state": st, "url": u, "title": t}) for u, s, at, st, t, by in seen
             if by == "watch" and s in ("failed", "saved") and u not in fresh and u not in listed]

    by_site: dict[str, list] = {}
    for kind, s in work:
        parts = urlsplit(s["url"])
        if not (parts.hostname or "").endswith(suffix):
            raise ValueError(f"{s['url']} is not an official {suffix} site")
        by_site.setdefault(f"{parts.scheme}://{parts.netloc}", []).append((kind, s))
    known = {u for u, *_ in seen}
    with ThreadPoolExecutor(8) as pool:
        results = [item for items in pool.map(
            lambda kv: visit(*kv, known, since, suffix, delay), by_site.items()) for item in items]

    saved = 0
    for item in results:
        if item["kind"] == "watch":
            con.execute("insert or replace into docs.watched_pages values (?, ?, ?, ?, ?)",
                        [item["url"], item["state"], "failed" if "error" in item else "ok",
                         item.get("error") or f"{item['new_links']} new links", now])
            continue
        detail = item.get("error") or item.get("skipped")
        status = "failed" if "error" in item else "skipped"
        if "pages" in item:
            outcome = save(con, data_dir, item, now)
            saved += outcome == "saved"
            status = "not relevant" if outcome == "not relevant" else "saved"
        con.execute("""insert into docs.links values (?, ?, ?, ?, ?, ?, ?)
            on conflict (url) do update set status = excluded.status, detail = excluded.detail,
                checked_at = excluded.checked_at, title = coalesce(excluded.title, title)""",
            [item["url"], item["state"], item.get("title"), item.get("found_by", "link"), status, detail, now])
    saved += read_by_hand(con, data_dir, now)
    match_flags(con)
    return {"saved": saved, "total": con.execute(
        "select count(*) from docs.documents where is_current").fetchone()[0]}


def report(con) -> None:
    """Say what needs a person: refused notices, and flagged states with no document."""
    latest = con.execute("select max(quarter) from main.number_status").fetchone()[0]
    flagged, covered = con.execute("""
        select count(distinct f.state), count(distinct d.state) from main.flags f
        left join docs.flag_documents d using (state, drug, quarter_start) where f.quarter = ?""", [latest]).fetchone()
    print(f"  {latest}: {covered} of {flagged} states with flags have a document that may explain one")
    for state, url, detail in con.execute(
            "select state, url, detail from docs.watched_pages where status = 'failed'").fetchall():
        print(f"  {state} bulletin page failed: {detail}\n    {url}")
    todo = con.execute("select state, url, detail from docs.links where status = 'failed' order by 1").fetchall()
    # A notice saved by hand settles the state's refused links.
    done = {r[0] for r in con.execute("select distinct state from docs.documents where found_by = 'by hand'").fetchall()}
    todo = [t for t in todo if t[0] not in done]
    if todo:
        print("  Please save these by hand in data/documents/by_hand/, named like NH_2025-10-09_title.pdf:")
    for state, url, detail in todo:
        print(f"    {state}: {detail}\n      {url}")
