"""Run the whole pipeline: python -m pipeline.run"""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from . import documents, drug_list
from .config import FOCUS_STATE, ROOT
from .download import download_all, latest, read_manifest
from .health import HealthStop, check_files, check_loaded
from .load import connect, load_version, rank_versions


def run_dbt(data_dir: Path, select: str | None = None) -> None:
    """Build every table, or only the selected ones."""
    env = {**os.environ, "AUDIT_DB": str((data_dir / "audit.duckdb").resolve()),
           "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"}
    dbt = Path(sys.executable).parent / "dbt"
    out = data_dir.resolve() / "dbt"
    result = subprocess.run(
        [str(dbt), "build", "--project-dir", str(ROOT / "dbt"), "--profiles-dir", str(ROOT / "dbt"),
         "--vars", json.dumps({"focus_state": FOCUS_STATE}), "--target-path", str(out / "target"), "--log-path", str(out / "logs"), "--quiet",
         *(["--select", select] if select else [])], env=env)
    if result.returncode:
        raise RuntimeError("dbt build failed; see the messages above")


def run(data_dir: Path, download: bool = True, dbt: bool = True, docs: bool = True) -> str:
    started = time.time()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    data_dir.mkdir(parents=True, exist_ok=True)
    con = connect(data_dir)
    con.execute("insert into ops.runs values (?, now(), null, 'running', null)", [run_id])
    status, detail = "failed", None
    try:
        if download:
            print("1. Download")
            download_all(data_dir)
            print(f"  drug list: {drug_list.collect(con, data_dir)} new versions")
        entries = read_manifest(data_dir)

        print("2. Check files and load")
        check_files(data_dir, entries)
        for name in dict.fromkeys(e["dataset"] for e in entries):
            for entry in [e for e in entries if e["dataset"] == name]:
                current = entry is latest(entries, name)
                try:
                    rows = load_version(con, data_dir, entry)
                except (duckdb.Error, OSError) as e:
                    if current:
                        raise HealthStop(f"{name}: file could not be read: {str(e).splitlines()[0]}") from e
                    print(f"  {name}: skipped unreadable old version {entry['sha256'][:12]}")
                    continue
                if rows is not None:
                    print(f"  {name}: loaded {rows:,} rows")
        rank_versions(con, entries)

        print("3. Health check")
        print(f"  passed, {check_loaded(con, run_id)} findings recorded")

        if dbt:
            print("4-6. Clean, build metrics and flag odd numbers")
            con.close()
            run_dbt(data_dir)
            con = connect(data_dir)
            held, total = con.execute(
                "select count(*) filter (status = 'held'), count(*) from main.number_status").fetchone()
            print(f"  {held:,} of {total:,} numbers held for review")

        if dbt and docs and download:
            print("7. Collect official notices")
            result = documents.collect(con, data_dir)
            print(f"  {result['saved']} new, {result['total']} in the library")
            documents.report(con)
        status = "complete"
    except HealthStop as e:
        status, detail = "stopped", str(e)
        raise
    except Exception as e:
        detail = str(e)
        raise
    finally:
        try:
            con.execute("select 1")
        except duckdb.Error:  # closed for dbt when the failure happened
            con = connect(data_dir)
        con.execute("update ops.runs set finished_at = now(), status = ?, detail = ? where run_id = ?",
                    [status, detail, run_id])
        con.close()
        print(f"Run {status} in {time.time() - started:.0f}s")
    return run_id


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-dir", type=Path, default=ROOT / "data")
    p.add_argument("--skip-download", action="store_true", help="stay offline: use the files and documents already saved")
    p.add_argument("--skip-dbt", action="store_true", help="stop after the health check")
    p.add_argument("--skip-documents", action="store_true", help="don't look for new notices")
    a = p.parse_args()
    code = 0
    try:
        run(a.data_dir, download=not a.skip_download, dbt=not a.skip_dbt, docs=not a.skip_documents)
    except HealthStop as e:
        print(f"STOPPED: {e}", file=sys.stderr)
        code = 2
    except Exception as e:
        print(f"FAILED: {e}", file=sys.stderr)
        code = 1
    if code or not a.skip_dbt:  # a run that stopped gets a page too, which says why
        from report.build import refresh  # here, because the report reads results through this module
        refresh(a.data_dir)
    return code


if __name__ == "__main__":
    sys.exit(main())
