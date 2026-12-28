"""Step 1: save every version of each CMS file.

CMS sometimes replaces a file without renaming it, so a version is identified
by the SHA-256 of its contents, never by its filename or catalog date.
"""
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import requests

from .config import CATALOG_URL, DATASETS, Dataset

TIMEOUT = (30, 120)


def read_manifest(data_dir: Path) -> list[dict]:
    path = data_dir / "manifest.json"
    return json.loads(path.read_text()) if path.exists() else []


def write_manifest(data_dir: Path, entries: list[dict]) -> None:
    path = data_dir / "manifest.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(entries, indent=2) + "\n")
    os.replace(tmp, path)


def latest(entries: list[dict], dataset: str) -> dict | None:
    """The version most recently served by CMS (entries are in fetch order)."""
    return next((e for e in reversed(entries) if e["dataset"] == dataset), None)


def find_url(dataset: Dataset) -> str:
    r = requests.get(CATALOG_URL.format(id=dataset.catalog_id), timeout=TIMEOUT)
    r.raise_for_status()
    dist = r.json()["distribution"][0]
    return dist.get("downloadURL") or dist["data"]["downloadURL"]


def fetch(dataset: Dataset, known: dict | None, data_dir: Path, url: str | None = None) -> dict | None:
    """Download one dataset. Returns a new manifest entry, or None if unchanged."""
    url = url or find_url(dataset)
    with requests.get(url, stream=True, timeout=TIMEOUT, headers={"Accept-Encoding": "identity"}) as r:
        r.raise_for_status()
        etag, modified = r.headers.get("ETag"), r.headers.get("Last-Modified")
        if (
            known and etag and known["url"] == url and known["etag"] == etag
            and known["last_modified"] == modified and (data_dir / known["path"]).exists()
        ):
            return None

        filename = url.rsplit("/", 1)[-1]
        folder = data_dir / "raw" / dataset.name
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f"{filename}.part"
        digest, size = hashlib.sha256(), 0
        with tmp.open("wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
                digest.update(chunk)
                size += len(chunk)
        expected = r.headers.get("Content-Length")
        if expected and int(expected) != size:
            tmp.unlink()
            raise IOError(f"{dataset.name}: got {size} bytes, expected {expected}")

    sha = digest.hexdigest()
    final = folder / sha[:12] / filename
    final.parent.mkdir(exist_ok=True)
    if final.exists():
        tmp.unlink()
    else:
        os.replace(tmp, final)
        final.chmod(0o444)  # raw files are never edited
    return {
        "dataset": dataset.name, "kind": dataset.kind, "sha256": sha,
        "path": str(final.relative_to(data_dir)), "url": url, "etag": etag,
        "last_modified": modified, "bytes": size,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def download_all(data_dir: Path, datasets=DATASETS, workers: int = 4) -> list[dict]:
    """Fetch everything that changed. Returns the new manifest entries."""
    data_dir.mkdir(parents=True, exist_ok=True)
    entries = read_manifest(data_dir)
    new, errors = [], []
    with ThreadPoolExecutor(workers) as pool:
        jobs = {d: pool.submit(fetch, d, latest(entries, d.name), data_dir) for d in datasets}
        for d, job in jobs.items():
            try:
                entry = job.result()
            except Exception as e:
                errors.append(f"{d.name}: {e}")
                continue
            if entry:
                new.append(entry)
                write_manifest(data_dir, entries + new)
            print(f"  {d.name}: {'new version ' + entry['sha256'][:12] if entry else 'unchanged'}", flush=True)
    if errors:
        raise RuntimeError("Download failed for " + "; ".join(errors))
    return new
