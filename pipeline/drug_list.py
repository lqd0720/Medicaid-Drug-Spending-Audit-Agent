"""The state's Preferred Drug List: what type each drug is, and whether the state prefers it.

The state publishes every version as a spreadsheet. The pipeline uses the lists to sort drugs
into types, and the agents use them to see when a drug's status changed.
"""
import io
import json
import warnings
import zipfile
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import openpyxl
import requests

from .documents import SOURCES, Refused, Site, list_links

HEADER = ["Drug Class", "Drug Name", "Dosage Form"]  # one or three status columns follow
STATUS = {"PREFERRED": "preferred", "PREFERRED_WITH_PA": "preferred with approval", "NON_PREFERRED": "not preferred"}


def open_sheet(body: bytes):
    """The first sheet. Excel's rare "strict" format is converted first, because openpyxl can't read it."""
    with zipfile.ZipFile(io.BytesIO(body)) as old:
        if b"purl.oclc.org/ooxml" in old.read("xl/workbook.xml"):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
                for name in old.namelist():
                    new.writestr(name, old.read(name)
                        .replace(b"purl.oclc.org/ooxml/spreadsheetml/main", b"schemas.openxmlformats.org/spreadsheetml/2006/main")
                        .replace(b"purl.oclc.org/ooxml/officeDocument/", b"schemas.openxmlformats.org/officeDocument/2006/"))
            body = out.getvalue()
    return openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True).worksheets[0]


def parse(body: bytes) -> list[tuple]:
    """Rows of (drug type, class, note, drug, form, status)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # openpyxl warns about page headers it can't read
        cells = [[str(c).strip() if c is not None else "" for c in (*r, *[None] * 6)[:6]]
                 for r in open_sheet(body).iter_rows(values_only=True)]
    start = next((i for i, r in enumerate(cells) if r[:3] == HEADER), None)
    if start is None:
        raise Refused("the drug list's columns have changed")
    rows, heading = [], ""
    for group, drug, form, *marks in cells[start + 1:]:
        heading = group or heading  # the type is written only on the first row of its block
        if not drug:
            continue
        # A heading looks like "TYPE : CLASS", sometimes followed by "*coverage notes".
        name, _, note = heading.partition("*")
        drug_type, _, drug_class = " ".join(name.split()).partition(" : ")
        note = " ".join(n.strip() for n in note.replace("*", " ").split("\n") if n.strip())
        # A status may carry a remark, such as "PREFERRED (only scabies under 4 y/o)"
        found = {STATUS.get(m.split()[0].upper()) for m in marks if m}
        rows.append((drug_type, drug_class, note or None, drug, form, found.pop() if len(found) == 1 else None))
    return rows


def collect(con, data_dir: Path, sources: dict | None = None, suffix: str = ".gov", delay: float = 1.0) -> int:
    """Save every new version of the list. A site problem is reported, and the saved lists are used."""
    sources = sources or json.loads(SOURCES.read_text())
    since, saved = date.fromisoformat(sources["since"]), 0
    for source in sources["drug_lists"]:
        known = {u for u, in con.execute("select distinct url from raw.drug_list").fetchall()}
        parts = urlsplit(source["url"])
        if not (parts.hostname or "").endswith(suffix):
            raise ValueError(f"{source['url']} is not an official {suffix} site")
        try:
            site = Site(f"{parts.scheme}://{parts.netloc}", suffix, delay)
            items = list_links(site, source, known, since)
        except (Refused, requests.RequestException) as e:
            print(f"  {source['state']} drug list page failed: {str(e)[:200]}")
            continue
        for item in items:
            try:
                if not item["published"]:
                    raise Refused("no date found")
                body = site.get(item["url"])
                rows = parse(body)
            except (Refused, requests.RequestException, zipfile.BadZipFile, KeyError, IndexError) as e:
                print(f"  drug list couldn't be read (retried next run): {item['url']}: {str(e)[:200]}")
                continue
            file = data_dir / "drug_lists" / source["state"] / f"{item['published']}.xlsx"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(body)
            con.execute(f"insert into raw.drug_list select ?, ?, ?, {', '.join(['unnest(?::varchar[])'] * 6)}",
                        [source["state"], item["published"], item["url"], *map(list, zip(*rows))])
            saved += 1
    return saved
