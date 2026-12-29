"""What one table cell means in words, so that code can write it into a story: python code only, no model.

A story says {f1}. This looks up the cell f1 points to, says what it is about and writes it with its unit.
A change is written with its direction, so "down 45%" can never become "up 45%".
"""
import re
from dataclasses import dataclass
from datetime import date

from .checks import as_number, same
from .packet import Table, shift

# column: what it measures, how to write it, whether it is a change
COLUMNS = {
    "spend_change_millions": ("spending", "millions", True), "spend_change_thousands": ("spending", "thousands", True), "spend_change_pct": ("spending", "percent", True),
    "price_change_pct": ("price", "percent", True), "prescriptions_change_pct": ("prescriptions", "percent", True), "change": ("prescriptions", "count", True),
    "spend_millions": ("spending", "millions", False), "spend": ("spending", "thousands", False), "prescriptions": ("prescriptions", "count", False),
    "managed_care_prescriptions": ("prescriptions through managed care", "count", False), "managed_care_spend_thousands": ("spending through managed care", "thousands", False),
    "fee_for_service_prescriptions": ("prescriptions paid directly by the state", "count", False), "fee_for_service_spend_thousands": ("spending paid directly by the state", "thousands", False),
    "units_per_prescription": ("units per prescription", "plain", False), "price_per_unit": ("price per unit", "dollars", False), "price": ("price per unit", "dollars", False),
    "national_price": ("national average price per unit", "dollars", False), "price_vs_national": ("price compared with the national average", "times", False),
    "cost_per_prescription": ("cost per prescription", "dollars", False),
    "states": ("states that reported this product", "count", False), "states_reporting": ("states that reported it", "count", False),
    "states_spend_down_over_30_pct": ("states where spending fell by more than 30%", "count", False), "states_spend_up_over_30_pct": ("states where spending rose by more than 30%", "count", False),
    "states_price_down_over_15_pct": ("states where the price fell by more than 15%", "count", False), "states_price_up_over_15_pct": ("states where the price rose by more than 15%", "count", False),
    "status": ("status on the state's drug list", "text", False), "drug_list_status": ("status on the state's drug list today", "text", False),
    "first_listed": ("on the state's drug list from", "text", False), "first_reported": ("first reported by any state in", "text", False),
}
QUARTER, EMPTY = r"\d{4}-Q\d", {"", "hidden", "no row", "held", "not settled", "not reviewed"}
ILLINOIS, TYPICAL, STATES = "Illinois", "the typical state", "the other states"
FELL = r"fell|fall|falls|falling|fallen|dropped|drop|drops|dropping|declined|decline|declines|declining|decreased|decrease|decreases|down|lower|shrank|shrunk|cut|cuts|reduction|loss|lost"
ROSE = r"rose|rise|rises|rising|risen|grew|grow|grows|growing|grown|growth|gain|gained|gains|increased|increase|increases|increasing|up|higher|added|jumped|jump|climbed|climb"


class NoFigure(Exception):
    """The cell can't be used in a story. The message says why."""


@dataclass
class Figure:
    about: str             # a drug, a type of drug or all drugs
    what: str              # what it measures
    where: str             # Illinois, the typical state or the other states
    quarter: str | None
    against: str | None    # the quarter a change is measured from
    kind: str
    value: object
    over: int | None = None  # for a count of states that moved: 1 if from the quarter before, 4 if from a year before

    @property
    def is_change(self) -> bool:
        return self.against is not None

    def when(self) -> str:
        return " against ".join(name(q) for q in (self.quarter, self.against) if q)

    def text(self) -> str:
        """As it stands alone, such as down 45%."""
        size = write(self.value, self.kind)
        if not self.is_change:
            return size
        return "unchanged" if not self.value else f"{'down' if self.value < 0 else 'up'} {size}"


def name(quarter: str) -> str:
    return f"{quarter[-2:]} {quarter[:4]}"


def short(v: float, places: int) -> str:
    out = f"{v:,.{places}f}"
    return out.rstrip("0").rstrip(".") if "." in out else out


def write(value, kind: str) -> str:
    if kind == "text":
        said = re.sub(QUARTER, lambda m: name(m[0]), str(value))
        return re.sub(r"\d{4}-\d\d-\d\d", lambda m: f"{date.fromisoformat(m[0]):%B} {date.fromisoformat(m[0]).day}, {m[0][:4]}", said)
    v = abs(value)
    if kind in ("millions", "thousands"):
        v *= {"millions": 1e6, "thousands": 1e3}[kind]
        return f"${short(v / 1e9, 2)} billion" if v >= 999.5e6 else f"${short(v / 1e6, 1)} million" if v >= 999.5e3 else f"${short(round(v, -3) if v >= 1000 else v, 0)}"
    if kind == "dollars":
        return f"${v:,.0f}" if v >= 100 else f"${v:,.2f}"
    if kind == "percent":
        return f"{short(v, 0 if v >= 9.95 else 1)}%"
    return short(v, 0) if kind == "count" else short(v, 2) + (" times" if kind == "times" else "")


def locate(tables: dict[str, Table], given: dict) -> tuple[Table | None, dict]:
    """The table a pointer means, and the pointer with that table's own number and row."""
    table = tables.get(given["table"])
    if table is None and (behind := next((t for t in tables.values() if t.columns[0] == "figure"), None)):
        # The model often names a figure by its cause and measure instead of its row. Code can tell which one it means
        cause, measure, value = (behind.columns.index(c) for c in ("cause", "measure", "value"))
        meant = [r[0] for r in behind.rows if r[0] in (given["table"], given["row"])
                 or (r[cause], r[measure]) == (given["table"], given["column"]) and same(r[value], given["value"])]
        if len(meant) == 1:
            table, given = behind, given | {"table": behind.id, "row": meant[0], "column": "value"}
    return table, given


def look_up(tables: dict[str, Table], quarter: str, given: dict, drugs: set[str]) -> Figure:
    """The cell a story points to. quarter: the one the report is about."""
    table, given = locate(tables, given)
    if table is None:
        raise NoFigure(f"there is no table {given['table']}")
    row = next((r for r in table.rows if str(r[0]).lower() == given["row"].strip().lower()), None)
    if row is None:
        raise NoFigure(f"{table.id} has no row {given['row']}")
    if given["column"] not in table.columns:
        raise NoFigure(f"{table.id} has no column {given['column']}")
    cells = dict(zip(table.columns, row))
    value, first = cells[given["column"]], table.columns[0]
    if value is None or str(value).strip().lower() in EMPTY:
        raise NoFigure(f"{table.id}, row {given['row']}, column {given['column']} has no figure ({value or 'blank'})")
    if not same(value, given["value"]):
        raise NoFigure(f"{table.id}, row {given['row']}, column {given['column']}: the value is {value}, not {given['value']}")

    column, about, now, back = given["column"], table.drug, quarter, 4 if table.span == "year" else 1
    if first == "figure":  # a figure behind a reviewed cause: its own row says what it is
        if column != "value":
            raise NoFigure(f"in {table.id}, only the column value holds figures")
        column, about, now, back = cells["measure"], cells["drug"], cells["quarter"], 1
        if re.fullmatch(QUARTER, cells["at"]):
            now = cells["at"]
        elif cells["at"] in drugs:
            about = cells["at"]
    elif first == "against":
        about, back = "All drugs", 4 if cells["against"] == "last year" else 1
    elif first in ("drug", "drug_type"):
        about = row[0]
    elif first == "quarter":
        now = row[0]
    elif first == "row" and "drug_code" in cells:
        back = 4
    where, plain = ILLINOIS, column
    if column.startswith(("typical_", "middle_")):
        where, plain = TYPICAL, column.split("_", 1)[1]
    elif column.startswith("states") or column == "first_reported":
        where = STATES
    if plain.endswith("_before"):
        now = shift(now, -back)
    plain = re.sub(r"_(before|now)$", "", plain)
    if plain not in COLUMNS:
        raise NoFigure(f"{given['column'] if first != 'figure' else column} isn't a figure a story can use")
    what, kind, is_change = COLUMNS[plain]
    if "drug_code" in cells:
        what += f" (product {cells['drug_code']}, {cells['payment_type']})"
    elif first == "row":
        what, now = what + (f" ({cells['form']})" if cells.get("form") else ""), None
    if kind == "text":
        return Figure(about, what, where, None, None, kind, value)
    number = as_number(value)
    if number is None:
        raise NoFigure(f"{table.id}, row {given['row']}, column {given['column']} isn't a number")
    moved = plain.startswith(("states_spend_", "states_price_"))
    return Figure(about, what, where, now, shift(now, -back) if is_change else None, kind, number, back if moved else None)


def fill(text: str, figures: dict[str, Figure]) -> tuple[str, list[str]]:
    """Write the figures into a text. Returns it with what doesn't read right."""
    # The unit is written here, so one the model typed as well is dropped
    text = re.sub(r"\$\s*(?=\{f\d+\})", "", text)
    text = re.sub(r"(\{f\d+\})\s*(?:%|percent\b|million\b|billion\b|thousand\b|times\b)", r"\1", text)
    problems = []
    for m in re.finditer(rf"\b({FELL}|{ROSE})\b[^.;{{}}]{{0,40}}\bfrom\s+\{{(f\d+)\}}[^.;{{}}]{{0,30}}\bto\s+\{{(f\d+)\}}", text, re.I):
        a, b = figures.get(m[2]), figures.get(m[3])
        if a and b and "text" not in (a.kind, b.kind) and a.what == b.what and (b.value < a.value) != bool(re.fullmatch(FELL, m[1], re.I)):
            problems.append(f"the text says '{m[1]}', but {{{m[2]}}} is {write(a.value, a.kind)} and {{{m[3]}}} is {write(b.value, b.kind)}")

    def put(m) -> str:
        if (f := figures.get(m[1])) is None:
            problems.append(f"{{{m[1]}}} has no entry in figures")
            return m[0]
        before, after = text[:m.start()], text[m.end():]
        size = write(f.value, f.kind)
        if not f.is_change:
            if re.search(r"\bby\s+$", before) and f.kind != "text":
                problems.append(f"{{{m[1]}}} is a level ({f.what}: {size}), not a change, so it can't follow 'by'")
            return size
        if re.search(r"\b(from|to|at)\s+$", before):
            problems.append(f"{{{m[1]}}} is a change ({f.text()}), not a level, so it can't follow 'from', 'to' or 'at'")
        said = re.search(rf"\b({FELL}|{ROSE})\s+(?:(?:by|of|about|roughly|only|just|another|an?|nearly|almost|around)\s+)*$", before, re.I) or re.match(rf"\s+({FELL}|{ROSE})\b", after, re.I)
        if not said and re.search(r"\bby\s+$", before):  # "the price also fell, by {f1}"
            said = re.search(rf"\b({FELL}|{ROSE})\b[^.;{{}}]{{0,40}}\bby\s+$", before, re.I)
            if not said:
                problems.append(f"{{{m[1]}}} is written as '{f.text()}', so it can't follow 'by' here")
        if not said:
            return f.text()
        if (f.value < 0) != bool(re.fullmatch(FELL, said[1], re.I)) or not f.value:
            problems.append(f"{{{m[1]}}} is {f.text()} ({f.about}, {f.what}, {f.where}), but the text says '{said[1]}'")
        return size

    done = re.sub(rf"\b({QUARTER})\b", lambda m: name(m[1]), re.sub(r"\{(f\d+)\}", put, text))
    return re.sub(r"\b1 (other )?states\b", lambda m: f"1 {m[1] or ''}state", done), problems
