import duckdb
import pytest

from pipeline.health import HealthStop
from pipeline.run import run


def query(cms, sql):
    with duckdb.connect(str(cms.dir / "audit.duckdb"), read_only=True) as con:
        return con.execute(sql).fetchall()


def go(cms):
    return run(cms.dir, download=False, dbt=False)


def test_clean_files_pass_with_no_findings(cms):
    cms.publish()
    go(cms)
    assert query(cms, "select * from ops.health_findings") == []
    assert query(cms, "select status from ops.runs") == [("complete",)]


def test_second_run_adds_no_rows(cms):
    cms.publish()
    go(cms)
    before = query(cms, "select count(*) from raw.sdud")
    go(cms)
    assert query(cms, "select count(*) from raw.sdud") == before


def test_leading_zeros_and_commas_survive(cms):
    cms.publish()
    go(cms)
    assert query(cms, "select count(*) from raw.sdud where ndc = '00002250680'")[0][0] > 0
    assert query(cms, "select count(*) from raw.sdud where product_name = 'OTHER, 1'")[0][0] > 0


def test_missing_file_stops_the_run(cms):
    cms.publish()
    cms.path("nadac_2025").unlink()
    with pytest.raises(HealthStop, match="nadac_2025: file is missing"):
        go(cms)


def test_dropped_column_stops_the_run(cms):
    cms.header["sdud_2025"].remove("State")
    for r in cms.rows["sdud_2025"]:
        del r[1]
    cms.publish()
    with pytest.raises(HealthStop, match="columns changed.*State"):
        go(cms)
    assert query(cms, "select status from ops.runs") == [("stopped",)]


def test_file_cut_short_on_disk_stops_the_run(cms):
    cms.publish()
    p = cms.path("sdud_2026")
    p.write_bytes(p.read_bytes()[:-500])
    with pytest.raises(HealthStop, match="sdud_2026"):
        go(cms)


def test_much_smaller_new_version_stops_the_run(cms):
    cms.publish()
    go(cms)
    cms.rows["sdud_2025"] = cms.rows["sdud_2025"][:100]
    cms.publish("sdud_2025")
    with pytest.raises(HealthStop, match="down from"):
        go(cms)


def test_missing_state_is_a_finding_not_a_stop(cms):
    cms.rows["sdud_2025"] = [r for r in cms.rows["sdud_2025"] if not (r[1] == "AL" and r[7] == "3")]
    cms.publish()
    go(cms)
    found = query(cms, "select check_name, state, quarter from ops.health_findings order by 1")
    assert ("missing_state_quarter", "AL", "2025-Q3") in found
    assert ("national_gap", None, "2025-Q3") in found
