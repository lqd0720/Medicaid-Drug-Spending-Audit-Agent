"""Builds a small, made-up copy of the CMS files that tests can damage on purpose."""
import csv
import hashlib

import pytest

from pipeline.config import COLUMNS, DATASETS
from pipeline.download import read_manifest, write_manifest

STATES = ["AL", "AZ", "CO", "CT", "FL", "GA", "IA", "ID", "IL", "KS", "NE", "NV"]
# drug code: (name, price per unit, units per prescription)
NAMED = {
    "00169413013": ("OZEMPIC 1", 320.0, 3),
    "00169452414": ("WEGOVY 2.4", 440.0, 3),
    "00002250680": ("ZEPBOUND 5", 510.0, 2),
}
# One very large, steady drug, so that no other drug dominates the state as in real data.
BIG = {"88888000001": ("BIGPILL 10", 3333.0, 30)}
# Too small to follow by name: they become "All other drugs".
OTHER = {f"99999{i:06d}": (f"OTHER, {i}", 2.0, 30) for i in range(20)}
DRUGS = {**NAMED, **BIG, **OTHER}
QUARTERS = {2024: [1, 2, 3, 4], 2025: [1, 2, 3, 4], 2026: [1, 2]}


def sdud_row(state, ndc, year, q, prescriptions):
    name, price, per_rx = DRUGS[ndc]
    units = prescriptions * per_rx
    spend = f"{units * price:.2f}"
    return ["FFSU", state, ndc, ndc[:5], ndc[5:9], ndc[9:], str(year), str(q), "false",
            name, f"{units:.3f}", str(prescriptions), spend, spend, "0.00"]


class Cms:
    """A fake set of CMS files. Change .rows, then .publish()."""

    def __init__(self, data_dir):
        self.dir = data_dir
        self.header = {d.name: list(COLUMNS[d.kind]) for d in DATASETS}
        self.rows = {d.name: [] for d in DATASETS}
        for year, qs in QUARTERS.items():
            for q in qs:
                for ndc in DRUGS:
                    for state in STATES:
                        self.rows[f"sdud_{year}"].append(sdud_row(state, ndc, year, q, 1000))
                    self.rows[f"sdud_{year}"].append(sdud_row("XX", ndc, year, q, 1000 * len(STATES)))
                for ndc, (name, price, _) in NAMED.items():
                    day = f"{q * 3 - 1:02d}/15/{year}"
                    self.rows[f"nadac_{year}"].append(
                        [name, ndc, str(price), day, "ML", "C/I", "N", "1", "B", "", "", day])
                months = [f"{year}{m:02d}" for m in range(q * 3 - 2, q * 3 + 1)]
                for state in STATES:
                    for month in months:
                        for version, people in (("P", "90000"), ("U", "100000")):
                            row = [state, state, month, "Y", version, "Y" if version == "U" else "N"]
                            self.rows["enrollment"].append(row + [people, "note, with comma"] * 19)

        for ndc, (name, _, _) in DRUGS.items():
            full = f"SMALL{chr(65 + int(ndc[5:]))} 5MG TABLETS" if ndc in OTHER else name + "MG PACK (30 CT)"
            row = ["2026", "3"] + ["x"] * 22
            row[3], row[10], row[15] = ndc, "ML" if ndc in NAMED else "TAB", full
            self.rows["drug_products"].append(row)

    def publish(self, *names):
        entries = read_manifest(self.dir)
        for d in DATASETS:
            if names and d.name not in names:
                continue
            tmp = self.dir / "tmp.csv"
            with tmp.open("w", newline="") as f:
                csv.writer(f).writerows([self.header[d.name], *self.rows[d.name]])
            sha = hashlib.sha256(tmp.read_bytes()).hexdigest()
            path = self.dir / "raw" / d.name / sha[:12] / "file.csv"
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.replace(path)
            entries.append({"dataset": d.name, "kind": d.kind, "sha256": sha,
                            "path": str(path.relative_to(self.dir)), "url": "test", "etag": None,
                            "last_modified": None, "bytes": path.stat().st_size, "fetched_at": ""})
        write_manifest(self.dir, entries)

    def path(self, name):
        return self.dir / next(e["path"] for e in reversed(read_manifest(self.dir)) if e["dataset"] == name)


@pytest.fixture
def cms(tmp_path):
    return Cms(tmp_path)
