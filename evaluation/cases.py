"""The 28 test cases and their answers. The agents must never see this file.

15 errors are planted in copies of the data. The other 13 are Illinois's own flagged numbers, left
as they are. Every answer was checked against the raw rows, and against an official source where the
data alone can't show the reason. The tune/score split was fixed before anything was scored.
"""
import random
from dataclasses import dataclass, field

# What an answer can say. "approve" releases the number; the other two keep it held.
VERDICTS = ("approve", "data error", "unclear")
CAUSES = {
    # data error
    "wrong_price": "spending is wrong for the quantity",
    "wrong_units": "units are wrong, while spending and prescriptions are right",
    "missing_spending": "prescriptions are there, but their spending is $0",
    "duplicate_rows": "the same rows are counted twice",
    "impossible_values": "a value can't exist, such as a negative amount",
    "incomplete_state": "part of the whole state's data is missing",
    "incomplete_drug": "part of one drug's data is missing or hidden",
    "wrong_drug": "one drug's data is filed under another drug",
    "wrong_revision": "a newer version of the file broke a number that was right before",
    # approve
    "price_change": "the drug's price really changed",
    "switched_drug": "patients moved between a drug and its generic, biosimilar or rival",
    "coverage_change": "the state or the maker changed whether or how the drug is covered",
    "left_market": "the drug is no longer sold",
    "use_change": "patients needed it more or less, for example because of the season",
    "earlier_quarter_wrong": "this number is right; the quarter before it was wrong",
    # unclear
    "no_explanation": "the evidence doesn't settle it",
}


@dataclass(frozen=True)
class Number:
    drug: str | None  # None means the whole state
    quarter: str
    verdict: str
    causes: tuple[str, ...] = ()
    also_ok: tuple[str, ...] = ()  # another verdict that is just as right


@dataclass(frozen=True)
class Case:
    name: str
    kind: str   # planted, real or unclear
    level: str  # easy, medium or hard; "-" for real and unclear cases
    half: str   # tune: used to improve the instructions. score: kept for the final score
    copy: str   # which copy of the data it is in
    numbers: tuple[Number, ...]
    why: str
    plant: tuple = ()               # (function in plant.py, its arguments)
    flagged: bool = True            # False if the SQL checks are expected to miss it
    spend: tuple = ()               # expected $ millions last quarter and this quarter, for unplanted cases
    sources: tuple[str, ...] = ()
    id: str = field(default="", compare=False)


def planted(name, level, half, copy, cause, plant, why, *numbers, flagged=True):
    drug, quarter = plant[1], plant[2]
    numbers = numbers or (Number(drug, quarter, "data error", (cause,)),)
    return Case(name, "planted", level, half, copy, numbers, why, plant, flagged)


def natural(name, kind, half, drug, quarter, spend, causes, why, *sources, also_ok=()):
    verdict = "approve" if kind == "real" else "unclear"
    return Case(name, kind, "-", half, "a", (Number(drug, quarter, verdict, causes, also_ok),), why,
                spend=spend, sources=sources)


MCO = "utilization_type = 'MCOU'"

CASES = [
    # ---------- planted errors ----------
    planted("Price 10 times too high", "easy", "tune", "b", "wrong_price",
            ("scale", "Aimovig", "2025-Q1", {"spend": 10}), "Every spending amount has one zero too many."),
    planted("Prescriptions with $0 of spending", "easy", "score", "b", "missing_spending",
            ("scale", "Qulipta", "2024-Q3", {"spend": 0, "where": MCO}), "Managed care rows report $0."),
    planted("Rows counted twice", "easy", "tune", "b", "duplicate_rows",
            ("repeat", "Vivitrol", "2025-Q3", {}), "Each row is in the file twice."),
    planted("A negative amount", "easy", "score", "b", "impossible_values",
            ("scale", "Tivicay", "2024-Q2", {"spend": -1, "largest": True}), "The largest row has a minus sign."),
    planted("Most managed care rows missing for the state", "easy", "tune", "c", "incomplete_state",
            ("drop", None, "2024-Q3", {"where": f"{MCO} and hash(ndc) % 10 > 3"}),
            "About 60% of managed care rows are gone, across all drugs."),
    planted("Units 10 times too high", "medium", "score", "b", "wrong_units",
            ("scale", "Dulera", "2025-Q2", {"units": 10}), "Spending and prescriptions are right."),
    planted("Managed care rows missing for one drug", "medium", "tune", "b", "incomplete_drug",
            ("drop", "Genvoya", "2024-Q4", {"where": MCO}), "Only fee-for-service rows are left."),
    planted("One month missing from a quarter", "medium", "score", "b", "incomplete_drug",
            ("scale", "Invega", "2024-Q3", {"units": 2 / 3, "prescriptions": 2 / 3, "spend": 2 / 3}),
            "Every amount is a third too low, for one quarter only."),
    planted("Spending filed under another drug", "medium", "tune", "b", "wrong_drug",
            ("move", "Tradjenta", "2025-Q4", {"to": "Spiriva Respimat"}),
            "Tradjenta's largest row was added to Spiriva Respimat.",
            Number("Tradjenta", "2025-Q4", "data error", ("wrong_drug",)),
            Number("Spiriva Respimat", "2025-Q4", "data error", ("wrong_drug",))),
    planted("Number cut in half by a later version", "medium", "score", "d", "wrong_revision",
            ("revise", "Briviact", "2025-Q3", {"units": 0.5, "prescriptions": 0.5, "spend": 0.5}),
            "The older version fits the quarters before and after; the current one is half of it."),
    planted("Rows missing during a real price cut", "hard", "tune", "b", "incomplete_drug",
            ("drop", "Eliquis", "2026-Q1", {"largest": True}),
            "The price really was cut nationwide that quarter, but the largest row is missing too."),
    planted("Rows missing while a drug is really falling", "hard", "score", "d", "incomplete_drug",
            ("drop", "Humira", "2025-Q2", {"largest": True}),
            "Humira really was losing patients, but the largest row is missing too."),
    planted("Price 20% too high", "hard", "tune", "b", "wrong_price",
            ("scale", "Concerta", "2025-Q4", {"spend": 1.2}), "Just over the 15% limit."),
    planted("The quarter before is wrong", "hard", "score", "b", "incomplete_drug",
            ("scale", "Lantus", "2024-Q4", {"units": 0.35, "prescriptions": 0.35, "spend": 0.35}),
            "Q4 2024 is far too low, so the correct Q1 2025 number looks like a jump.",
            Number("Lantus", "2024-Q4", "data error", ("incomplete_drug",)),
            Number("Lantus", "2025-Q1", "approve", ("earlier_quarter_wrong",))),
    planted("Price 12% too high", "hard", "tune", "b", "wrong_price",
            ("scale", "Xarelto", "2025-Q2", {"spend": 1.12}),
            "Under the 15% limit, so the checks should miss it. It tests them, not the agent.", flagged=False),

    # ---------- real changes ----------
    natural("Jardiance price cut", "real", "tune", "Jardiance", "2026-Q1", (36.59, 20.14), ("price_change",),
            "Prescriptions were flat. The national average cost fell from $20.13 to $11.20 a tablet, and the "
            "typical state's price fell as much."),
    natural("Januvia price cut", "real", "score", "Januvia", "2025-Q1", (9.90, 5.34), ("price_change",),
            "The national average cost fell from $18.33 to $10.56 a tablet, and the typical state's price fell "
            "as much. The maker cut the list price by 42%.",
            "https://www.statnews.com/2025/01/03/biotech-news-neumora-merck-roche-depression-eli-lilly-medicaid-the-readout/"),
    natural("Humira patients move to biosimilars", "real", "score", "Humira", "2025-Q3", (31.77, 9.56),
            ("switched_drug",),
            "Humira lost 2,650 prescriptions; Simlandi and adalimumab-adbm gained 1,928. The drug list prefers "
            "those two, with approval, and not Humira.",
            "https://hfs.illinois.gov/medicalproviders/pharmacy/preferred/archivedpdl.html"),
    natural("Insulin aspart becomes preferred", "real", "score", "Insulin Aspart", "2025-Q2", (0.08, 0.34),
            ("coverage_change",),
            "The drug list moved it from not preferred to preferred on May 1, 2025. Prescriptions rose 344% and "
            "kept rising; in the typical state spending rose 3%.",
            "https://hfs.illinois.gov/medicalproviders/pharmacy/preferred/archivedpdl.html"),
    natural("Victoza patients move to the generic", "real", "tune", "Victoza", "2025-Q1", (2.37, 0.71),
            ("switched_drug",),
            "Victoza lost 1,956 prescriptions while generic liraglutide gained 1,401. The first generic arrived in 2024.",
            "https://www.fda.gov/news-events/press-announcements/"
            "fda-approves-first-generic-once-daily-glp-1-injection-lower-blood-sugar-patients-type-2-diabetes"),
    natural("Paxlovid after the winter", "real", "tune", "Paxlovid", "2025-Q2", (3.26, 0.81), ("use_change",),
            "Prescriptions fell 75% at a flat price. The typical state fell 64%, and 56% in the same quarter of 2024."),
    natural("Oxbryta taken off the market", "real", "score", "Oxbryta", "2024-Q4", (1.22, 0.0), ("left_market",),
            "It disappears from almost every state in the quarter after its maker withdrew it.",
            "https://www.fda.gov/drugs/drug-safety-and-availability/"
            "fda-alerting-patients-and-health-care-professionals-about-voluntary-withdrawal-oxbryta-market-due"),
    natural("Xifaxan loses Medicaid coverage", "real", "tune", "Xifaxan", "2025-Q4", (3.77, 0.0), ("coverage_change",),
            "Its maker left the Medicaid Drug Rebate Program on October 1, 2025, so Medicaid stopped paying for it. "
            "It falls from 52 states and territories to 8.",
            "https://www.maine.gov/dhhs/oms/providers/provider-bulletins/discontinuation-coverage-xifaxan-rifaximin-2025-09-18",
            "https://medicaid.ncdhhs.gov/blog/2025/10/09/discontinuation-coverage-xifaxan-rifaximin"),

    # ---------- not enough evidence ----------
    natural("Sublocade's hidden quarter", "unclear", "tune", "Sublocade", "2024-Q2", (2.95, 0.15), (),
            "Every managed care value is hidden, with 1,467 prescriptions the quarter before and 1,123 the quarter "
            "after. The real total can't be known, so it must not be approved.", also_ok=("data error",)),
    natural("Keytruda's one-quarter jump", "unclear", "score", "Keytruda", "2024-Q4", (4.15, 8.47), (),
            "Fee-for-service prescriptions tripled for one quarter, and rose sharply for four other hospital-given "
            "cancer drugs, but not in other states. A July 2024 notice says hospital chemotherapy claims back to August "
            "2023 would be adjusted, which could put several quarters in one. It gives no date, so it settles nothing.",
            "https://hfs.illinois.gov/medicalproviders/notices/notice.prn240715a.html"),
    natural("Remicade's low price", "unclear", "score", "Remicade", "2025-Q1", (0.53, 0.39), (),
            "Illinois plans report about a tenth of the national cost, and it is low in almost every quarter. That could be how plans "
            "report hospital drugs, or missing amounts."),
    natural("Avastin's swinging price", "unclear", "tune", "Avastin", "2025-Q2", (1.54, 1.15), (),
            "The price moved by 39 to 69% in four of eight quarters, up and down, and not in other states."),
    natural("Remodulin's price jump", "unclear", "score", "Remodulin", "2026-Q1", (1.01, 1.65), (),
            "Managed care paid 45% more per unit for one quarter. Few patients use it, and the next quarter is "
            "incomplete, so there is nothing to confirm it."),
]

# For a live demo: errors in the quarter the dashboard shows. Never used for scoring.
DEMO = [
    planted("Price 10 times too high", "easy", "-", "a", "wrong_price",
            ("scale", "Nurtec", "2026-Q1", {"spend": 10}), "Every spending amount has one zero too many."),
    planted("Rows counted twice", "easy", "-", "a", "duplicate_rows",
            ("repeat", "Verzenio", "2026-Q1", {}), "Each row is in the file twice."),
    planted("Managed care rows missing for one drug", "medium", "-", "a", "incomplete_drug",
            ("drop", "Entresto", "2026-Q1", {"where": MCO}), "Only fee-for-service rows are left."),
    planted("Rows missing during a real price cut", "hard", "-", "a", "incomplete_drug",
            ("drop", "Eliquis", "2026-Q1", {"largest": True}),
            "The price really was cut nationwide that quarter, but the largest row is missing too."),
]


def number_cases(cases: list[Case]) -> None:
    """Give each case a number that says nothing about its type."""
    ids = list(range(1, len(cases) + 1))
    random.Random(2026).shuffle(ids)
    for case, i in zip(cases, ids):
        object.__setattr__(case, "id", f"c{i:02d}")


number_cases(CASES)
number_cases(DEMO)
