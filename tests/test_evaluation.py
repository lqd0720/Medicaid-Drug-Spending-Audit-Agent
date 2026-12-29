"""The planted errors must not give themselves away, and the scorer must score known answers correctly."""
import json

import duckdb
import pytest

from agent.causes import ALL_CAUSES, VERDICTS
from evaluation import baseline
from evaluation.build import check_copy, copy_data, flagged, questions
from evaluation.cases import CASES, DEMO
from evaluation.plant import ACTIONS
from evaluation.score import grade_case, report, score
from pipeline.run import run

HELD = {(c.copy, n.drug, n.quarter): c.flagged for c in CASES for n in c.numbers}


def key(verdict=None):
    """The perfect answers, or the same verdict for every number."""
    return [{"case": c.id, "run": 1, "drug": n.drug, "quarter": n.quarter, "verdict": verdict or n.verdict,
             "cause": (n.causes or ("no_explanation",))[0], "evidence": [], "cost_usd": 0.01}
            for c in CASES if c.flagged for n in c.numbers]


def outcomes(answers):
    results = score(CASES, HELD, answers)["results"]
    return {o: sum(r["outcome"] == o for r in results) for o in {r["outcome"] for r in results}}


def test_the_cases_are_complete():
    assert [sum(c.kind == k for c in CASES) for k in ("planted", "real", "unclear")] == [15, 8, 5]
    assert [sum(c.half == h for c in CASES) for h in ("tune", "score")] == [14, 14]
    assert len({c.id for c in CASES}) == len({c.name for c in CASES}) == 28
    for n in (n for c in CASES + DEMO for n in c.numbers):
        assert n.verdict in VERDICTS and set(n.causes) <= set(ALL_CAUSES) and (n.causes or n.verdict == "unclear")


def test_questions_do_not_contain_answers():
    asked = questions(CASES)
    assert len(asked) == 27 and {k for q in asked for k in q} == {"case", "copy", "numbers"}
    text = json.dumps(asked)
    assert not any(word in text for word in [*ALL_CAUSES, "planted", "unclear", "real", "tune"])
    order = [next(c.kind for c in CASES if c.id == q["case"]) for q in asked]
    assert order != sorted(order)  # the numbering doesn't group the types


def test_known_answers_get_the_right_score():
    # Perfect answers still miss the one error the SQL checks don't flag.
    assert outcomes(key()) == {"right": 27, "missed by the checks": 1}
    assert sum(r["cause"] for r in score(CASES, HELD, key())["results"]) == 27
    # Approving everything releases every error and every unclear number.
    assert outcomes(key("approve")) == {"bad approval": 19, "missed by the checks": 1, "right": 8}
    # Sending everything to a person is safe, but only the unclear cases count as right.
    assert outcomes(key("unclear")) == {"sent to a person": 22, "missed by the checks": 1, "right": 5}
    # Calling everything an error raises false alarms, including on the number after a wrong quarter.
    assert outcomes(key("data error")) == {"right": 14, "false alarm": 9, "missed by the checks": 1, "overconfident": 4}
    # Answers code can't read: everything stays held.
    assert outcomes([a | {"cause": "because"} for a in key()]) == {"sent to a person": 27, "missed by the checks": 1}


def test_cases_that_were_not_asked_are_left_out():
    some = [a for a in key() if a["case"] in sorted({a["case"] for a in key()})[:4]]
    s = score(CASES, HELD, some)
    assert (s["asked"], s["to_ask"], len(s["results"])) == (4, 27, 5)  # and the error no check flagged
    assert s["cost"] == pytest.approx(0.01 * len(some) / 4) and "PARTIAL: only 4 of 27" in report(s)
    assert "PARTIAL" not in report(score(CASES, HELD, key()))


def test_right_verdict_with_the_wrong_cause_is_counted_apart():
    case = next(c for c in CASES if c.name == "Rows counted twice")
    n = case.numbers[0]
    said = {(n.drug, n.quarter): {"verdict": "data error", "cause": "wrong_price"}}
    assert grade_case(case, HELD, said) == ("right", False)


def test_repeated_runs_and_costs():
    answers = key() + [a | {"run": 2, "moved_up": True} for a in key()]
    answers[-1] = answers[-1] | {"verdict": "unclear" if answers[-1]["verdict"] != "unclear" else "approve"}
    s = score(CASES, HELD, answers)
    assert (s["runs"], s["stable"], s["moved_up"]) == (2, 27, 27)
    assert "27 of 28 (96%)" in report(s)


PLANTS = {"wrong price": ("scale", "Ozempic", {"spend": 10}), "missing": ("drop", "Ozempic", {}),
          "twice": ("repeat", "Ozempic", {}), "moved": ("move", "Ozempic", {"to": "Wegovy"}),
          "revised": ("revise", "Ozempic", {"units": 0.4, "prescriptions": 0.4, "spend": 0.4})}


@pytest.fixture
def source(cms):
    cms.publish()
    run(cms.dir, download=False)
    return cms.dir


def totals(con, state):
    return con.execute("""select sum(units_reimbursed::double), sum(number_of_prescriptions::bigint),
            sum(total_amount_reimbursed::double),
            sum(abs(total_amount_reimbursed::double - medicaid_amount_reimbursed::double - non_medicaid_amount_reimbursed::double))
        from raw.sdud join ops.file_versions using (dataset, version_id) where recency = 1 and state = ?""", [state]).fetchone()


def test_planted_errors_do_not_give_themselves_away(source, tmp_path):
    for name, (action, drug, options) in PLANTS.items():
        copy_data(source, tmp_path / name)
        with duckdb.connect(str(tmp_path / name / "audit.duckdb")) as con:
            before = totals(con, "IL"), totals(con, "XX")
            ACTIONS[action](con, drug, "2025-Q2", **options)
            after = totals(con, "IL"), totals(con, "XX")
        illinois, nation = ([b - a for a, b in zip(x, y)][:3] for x, y in zip(before, after))
        assert illinois == pytest.approx(nation, abs=0.05), name  # the national rows moved by the same amount
        assert after[0][3] < 0.05 and after[1][3] < 0.05, name  # the parts still add up
        assert (illinois == pytest.approx([0, 0, 0], abs=0.05)) == (name == "moved"), name
    # The original was never touched.
    with duckdb.connect(str(source / "audit.duckdb"), read_only=True) as con:
        assert totals(con, "IL")[2] == pytest.approx(before[0][2])


def test_an_unexpected_flag_stops_the_build(source):
    before = flagged(source / "audit.duckdb")
    cases = [c for c in DEMO if c.numbers[0].drug == "Trintellix"]
    after = before | {("Trintellix", "2026-Q1"): {"price_change"}, ("Trintellix", "2026-Q2"): {"price_change"}}
    assert "all expected" in check_copy("a", cases, before, after, source)
    with pytest.raises(RuntimeError, match="also changed for .*Wegovy"):
        check_copy("a", cases, before, after | {("Wegovy", "2025-Q1"): {"price_change"}}, source)
    with pytest.raises(RuntimeError, match="is not flagged"):
        check_copy("a", cases, before, before, source)


def test_the_rules_read_every_flag_on_a_number(source, tmp_path):
    copy_data(source, tmp_path / "a")
    with duckdb.connect(str(tmp_path / "a" / "audit.duckdb")) as con:
        ACTIONS["scale"](con, "Ozempic", "2025-Q2", spend=10)
    run(tmp_path / "a", download=False)
    asked = [{"case": "c01", "copy": "a", "numbers": [{"drug": "Ozempic", "quarter": "2025-Q2"}]}]
    answer, = baseline.run(tmp_path, asked)
    assert (answer["verdict"], answer["cause"]) == ("data error", "wrong_price")
