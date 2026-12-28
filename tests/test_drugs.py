"""Drug names, types and the dashboard table. No drug is named in the pipeline's code."""
import io
from datetime import date

import duckdb
import openpyxl
import pytest

from pipeline import drug_list
from pipeline.documents import Refused
from pipeline.load import connect
from pipeline.run import run


def spreadsheet(*rows):
    book = openpyxl.Workbook()
    for r in [[], drug_list.HEADER + ["Preferred", "Preferred With PA", "Non-Preferred"], *rows]:
        book.active.append(r)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_the_type_carries_down_and_notes_are_split_off():
    rows = drug_list.parse(spreadsheet(
        ["DIABETES : GLP-1", "OZEMPIC", "SOPN", None, None, "NON_PREFERRED"],
        [None, "RYBELSUS", "TABS", None, "PREFERRED_WITH_PA", None],
        ["OBESITY\n\n*For heart risk only.\n\n*Not for weight loss.", "WEGOVY", "SOAJ", "PREFERRED", None, None]))
    assert rows == [
        ("DIABETES", "GLP-1", None, "OZEMPIC", "SOPN", "not preferred"),
        ("DIABETES", "GLP-1", None, "RYBELSUS", "TABS", "preferred with approval"),
        ("OBESITY", "", "For heart risk only. Not for weight loss.", "WEGOVY", "SOAJ", "preferred")]


def test_the_older_layout_has_one_status_column():
    book = openpyxl.Workbook()
    for r in [["Drug Class", "Drug Name", "Dosage Form", "PDL Status"], ["SKIN", "ELIMITE", "CREA", "PREFERRED (only under 4 y/o)"],
              [None, "OTHERCREAM", "CREA", "NON_PREFERRED"]]:
        book.active.append(r)
    out = io.BytesIO()
    book.save(out)
    assert [(r[0], r[3], r[5]) for r in drug_list.parse(out.getvalue())] == [
        ("SKIN", "ELIMITE", "preferred"), ("SKIN", "OTHERCREAM", "not preferred")]


def test_a_changed_layout_is_refused():
    book = openpyxl.Workbook()
    book.active.append(["Something", "else"])
    out = io.BytesIO()
    book.save(out)
    with pytest.raises(Refused, match="columns have changed"):
        drug_list.parse(out.getvalue())


def add_list(cms, effective, *rows):
    con = connect(cms.dir)
    con.executemany("insert into raw.drug_list values ('IL', ?, 'https://x.gov/' || ?, ?, ?, ?, ?, ?, ?)",
                    [(effective, str(effective), *r) for r in rows])
    con.close()


def test_types_status_changes_and_dashboard(cms):
    old = [("DIABETES", "GLP-1", None, "OZEMPIC", "SOPN", "not preferred"),
           ("DIABETES", "GLP-1", None, "OZEMPIC 1MG PACK", "SOPN", "not preferred")]
    add_list(cms, date(2025, 4, 1), *old)
    add_list(cms, date(2025, 7, 1), *old, ("OBESITY", "", "Not for weight loss.", "WEGOVY", "SOAJ", "not preferred"))
    add_list(cms, date(2025, 10, 1), ("DIABETES", "GLP-1", None, "OZEMPIC", "SOPN", "preferred"),
             ("OBESITY", "", "Not for weight loss.", "WEGOVY", "SOAJ", "not preferred"))
    cms.publish()
    run(cms.dir, download=False)
    with duckdb.connect(str(cms.dir / "audit.duckdb"), read_only=True) as con:
        q = lambda sql: con.execute(sql).fetchall()
        # The longer listed name rolls up into the shorter one; unlisted drugs say so.
        assert dict(q("select distinct drug, drug_type from int_drugs")) == {
            "Ozempic": "Diabetes", "Wegovy": "Obesity", "Zepbound": "Not on the state's drug list",
            "Bigpill": "Not on the state's drug list", "All other drugs": "All other drugs"}
        assert q("""select status, first_listed, last_listed, is_current from drug_status
                    where listed_name = 'Ozempic' order by first_listed""") == [
            ("not preferred", date(2025, 4, 1), date(2025, 7, 1), False),
            ("preferred", date(2025, 10, 1), date(2025, 10, 1), True)]
        assert q("select first_listed, note from drug_status where drug = 'Wegovy'") == [
            (date(2025, 7, 1), "Not for weight loss.")]
        # The three levels hold the same total, and only the focus state is there.
        totals = q("select level, sum(spend) from dashboard_summary where quarter = '2026-Q1' group by 1")
        assert len(totals) == 3 and len({t for _, t in totals}) == 1
        assert q("select distinct state from dashboard_summary") == [("IL",)]
        assert q("""select name from dashboard_summary
                    where level = 'drug' and quarter = '2026-Q1' and rank_by_spend = 1""") == [("Bigpill",)]
