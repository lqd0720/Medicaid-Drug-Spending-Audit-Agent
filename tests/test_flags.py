"""Plant errors and a real change, then check that the SQL checks find them and nothing else."""
import duckdb
import pytest

from pipeline.run import run

OZEMPIC, WEGOVY, ZEPBOUND = "00169413013", "00169452414", "00002250680"


def scale(row, spend=1.0, volume=1.0):
    row[10] = f"{float(row[10]) * volume:.3f}"
    row[11] = str(round(int(row[11]) * volume))
    row[12] = row[13] = f"{float(row[12]) * volume * spend:.2f}"


def pick(rows, state, q, ndc):
    return next(r for r in rows if (r[1], r[7], r[2]) == (state, q, ndc))


@pytest.fixture
def results(cms):
    # Arizona: Ozempic spend entered ten times too high.
    scale(pick(cms.rows["sdud_2025"], "AZ", "2", OZEMPIC), spend=10)
    # Colorado: Wegovy volume collapses for good, as when coverage ends.
    for q in "12":
        scale(pick(cms.rows["sdud_2026"], "CO", q, WEGOVY), volume=0.05)
    # Alabama: the last quarter arrives with most of the state's rows missing.
    al = [r for r in cms.rows["sdud_2026"] if r[1] == "AL" and r[7] == "2"]
    drop = [r for r in al if r[2] == ZEPBOUND or r[2].startswith("99999")][:15]
    cms.rows["sdud_2026"] = [r for r in cms.rows["sdud_2026"] if r not in drop]
    # Illinois: every Ozempic value is hidden in one quarter.
    hidden = pick(cms.rows["sdud_2024"], "IL", "4", OZEMPIC)
    hidden[8], hidden[10:] = "true", [""] * 5
    cms.publish()
    # Connecticut: CMS later revises one number in the 2024 file.
    scale(pick(cms.rows["sdud_2024"], "CT", "2", WEGOVY), volume=1.3)
    cms.publish("sdud_2024")

    run(cms.dir, download=False)
    with duckdb.connect(str(cms.dir / "audit.duckdb"), read_only=True) as con:
        yield con


def causes(con, state, quarter):
    return {(d, c): cause for d, c, cause in con.execute(
        "select drug, check_name, rule_cause from flags where state = ? and quarter = ?",
        [state, quarter]).fetchall()}


def test_planted_problems(results):
    con = results
    az = causes(con, "AZ", "2025-Q2")
    assert az[("Ozempic injection", "price_vs_nadac")] == "data error"
    assert az[("Ozempic injection", "price_change")] == "data error"

    assert causes(con, "CO", "2026-Q1") == {("Wegovy injection", "spend_change"): "real change"}
    assert causes(con, "CO", "2026-Q2") == {}

    # Alabama lost most of its rows, so its total fell too and all its numbers are held.
    al = causes(con, "AL", "2026-Q2")
    assert al.pop(("Zepbound", "spend_change")) == "data error"
    assert {d for d, _ in al} == {"Ozempic injection", "Wegovy injection", "Zepbound"}
    assert {c for _, c in al} == {"state_prescriptions"}
    assert causes(con, "CT", "2024-Q2") == {("Wegovy injection", "revision"): "data error"}

    # Hidden is unknown, not zero: flagged as hidden, never as a fall in spending.
    assert causes(con, "IL", "2024-Q4") == {("Ozempic injection", "hidden_rows"): "unclear"}
    assert con.execute("""select spend from metrics_state_drug_quarter
        where state = 'IL' and quarter = '2024-Q4' and drug = 'Ozempic injection'""").fetchone() == (None,)

    # No false alarms. Arizona's number is also odd in the next quarter, when it returns to normal.
    flagged = set(con.execute("select distinct state, quarter from flags").fetchall())
    assert flagged == {("AZ", "2025-Q2"), ("AZ", "2025-Q3"), ("CO", "2026-Q1"),
                       ("AL", "2026-Q2"), ("CT", "2024-Q2"), ("IL", "2024-Q4")}

    # Flagged numbers are held; the national total is never treated as a state.
    assert con.execute("select count(*) from number_status s join flags using (state, drug, quarter_start) where status <> 'held'").fetchone() == (0,)
    assert con.execute("select count(*) from number_status where state = 'XX'").fetchone() == (0,)
    # Only the current version is counted.
    assert con.execute("select max(recency) from ops.file_versions where dataset = 'sdud_2024'").fetchone() == (2,)


def test_state_total_that_moves_holds_the_whole_state(cms):
    """Every row arrives, but the amounts inside them are off. No single number looks odd."""
    for row in cms.rows["sdud_2026"]:
        if row[7] == "2" and row[1] in ("FL", "GA", "ID"):
            scale(row, volume={"FL": 0.7, "GA": 1.2, "ID": 0.88}[row[1]])
    hidden = pick(cms.rows["sdud_2026"], "FL", "2", OZEMPIC)
    hidden[8], hidden[10:] = "true", [""] * 5
    cms.publish()
    run(cms.dir, download=False)
    with duckdb.connect(str(cms.dir / "audit.duckdb"), read_only=True) as con:
        assert set(con.execute("select distinct state, quarter, check_name from flags").fetchall()) == {
            ("FL", "2026-Q2", "state_prescriptions"), ("GA", "2026-Q2", "state_prescriptions"),
            ("FL", "2026-Q2", "hidden_rows")}
        assert set(causes(con, "FL", "2026-Q2").values()) == {"data error", "unclear"}
        assert set(causes(con, "GA", "2026-Q2").values()) == {"unclear"}
        held = con.execute("select state, count(*) from number_status where status = 'held' group by 1 order by 1").fetchall()
        assert held == [("FL", 3), ("GA", 3)]
