"""Step 2: load every saved file version into DuckDB, all columns as text.

Text keeps the leading zeros in drug codes and leaves hidden values blank.
"""
from pathlib import Path

import duckdb

from .config import COLUMNS, snake


def connect(data_dir: Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(data_dir / "audit.duckdb"))
    con.execute("create schema if not exists raw")
    con.execute("create schema if not exists ops")
    for kind, columns in COLUMNS.items():
        cols = ", ".join(f"{snake(c)} varchar" for c in columns)
        con.execute(f"create table if not exists raw.{kind} (dataset varchar, version_id varchar, {cols})")
    con.execute("""
        create table if not exists raw.drug_list (
            state varchar, effective date, url varchar, drug_type varchar, drug_class varchar,
            note varchar, drug varchar, form varchar, status varchar)""")
    con.execute("""
        create table if not exists ops.file_versions (
            dataset varchar, kind varchar, version_id varchar, sha256 varchar,
            path varchar, url varchar, last_modified varchar, bytes bigint,
            row_count bigint, loaded_at timestamptz default now(),
            recency integer,  -- 1 = current version, 2 = the one before, ...
            primary key (dataset, version_id))""")
    # What the audit agent or a person decided. dbt only reads it, so a pipeline run never loses a decision.
    con.execute("""
        create table if not exists ops.decisions (
            decided_at timestamptz default now(),
            decided_by varchar,   -- agent or person
            state varchar,
            drug varchar,         -- null means every drug in the state
            quarter varchar,
            fingerprint varchar,  -- the number as it was reviewed: if it changes, the decision expires
            verdict varchar, cause varchar, other_drug varchar,
            official boolean,     -- a notice or the drug list backs the cause
            evidence varchar, notices varchar,  -- JSON
            explanation varchar, to_person varchar, agent_verdict varchar, agent_cause varchar,
            model varchar, run_id varchar)""")
    con.execute("""
        create table if not exists ops.audits (
            run_id varchar primary key, quarter varchar, started_at timestamptz, finished_at timestamptz,
            status varchar, detail varchar, model varchar, cases integer, cost_usd double)""")
    # What the insight agent wrote. Figures are kept as pointers to table cells, and looked up again for every page.
    con.execute("""
        create table if not exists ops.stories (
            written_at timestamptz default now(), run_id varchar, quarter varchar, model varchar,
            mark varchar,     -- what they were written from: if it is the same, they are reused
            stories varchar, dropped varchar,  -- JSON
            cost_usd double)""")
    con.execute("alter table ops.stories add column if not exists web varchar")  # JSON: the facts from outside the data they could cite
    # What a web search found about one drug's change, also when that was nothing. The same question is never paid for twice.
    con.execute("""
        create table if not exists ops.lookups (
            looked_at timestamptz default now(), quarter varchar, drug varchar,
            mark varchar,     -- the question, the instructions and the model
            facts varchar,    -- JSON
            cost_usd double)""")
    con.execute("""
        create table if not exists ops.runs (
            run_id varchar primary key, started_at timestamptz,
            finished_at timestamptz, status varchar, detail varchar)""")
    con.execute("""
        create table if not exists ops.health_findings (
            run_id varchar, severity varchar, check_name varchar, dataset varchar,
            state varchar, quarter varchar, detail varchar)""")
    return con


def load_version(con: duckdb.DuckDBPyConnection, data_dir: Path, entry: dict) -> int | None:
    """Load one file version in a single transaction. Returns rows, or None if already loaded."""
    version_id = entry["sha256"][:12]
    if con.execute(
        "select 1 from ops.file_versions where dataset = ? and version_id = ?",
        [entry["dataset"], version_id],
    ).fetchone():
        return None

    kind = entry["kind"]
    con.execute("begin")
    try:
        # Quoting is explicit because some drug names contain commas and
        # DuckDB's auto-detection misses them in a large file.
        rows = con.execute(
            f"""insert into raw.{kind}
                select ?, ?, * from read_csv(?, header = true, all_varchar = true,
                    auto_detect = false, delim = ',', quote = '"', escape = '"',
                    columns = {{{", ".join(f"'{snake(c)}': 'VARCHAR'" for c in COLUMNS[kind])}}})""",
            [entry["dataset"], version_id, str(data_dir / entry["path"])],
        ).fetchone()[0]
        con.execute(
            """insert into ops.file_versions
                   (dataset, kind, version_id, sha256, path, url, last_modified, bytes, row_count)
               values (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [entry["dataset"], kind, version_id, entry["sha256"], entry["path"],
             entry["url"], entry["last_modified"], entry["bytes"], rows],
        )
        con.execute("commit")
    except Exception:
        con.execute("rollback")
        raise
    return rows


def rank_versions(con: duckdb.DuckDBPyConnection, entries: list[dict]) -> None:
    """Number each dataset's versions from newest (1) using the manifest order."""
    order: dict[str, list[str]] = {}
    for e in reversed(entries):
        versions = order.setdefault(e["dataset"], [])
        if e["sha256"][:12] not in versions:
            versions.append(e["sha256"][:12])
    con.execute("begin")
    for dataset, versions in order.items():
        for i, version_id in enumerate(versions, 1):
            con.execute(
                "update ops.file_versions set recency = ? where dataset = ? and version_id = ?",
                [i, dataset, version_id])
    con.execute("commit")
