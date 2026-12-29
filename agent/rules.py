"""What the simple SQL rules say about a number. Used by code only: to decide which cases get a second look, and
as the score the agent has to beat. The agent never sees it."""

# The order the checks are listed in flags.sql: values wrong by themselves come first
CHECKS = ["invalid_values", "zero_spend", "cost_per_prescription", "price_vs_nadac", "units_per_prescription",
          "missing_row", "spend_change", "spend_from_nothing", "price_change", "hidden_rows", "state_prescriptions", "revision"]
VERDICT = {"data error": "data error", "real change": "approve", "unclear": "unclear"}


def answer(con, drug: str | None, quarter: str) -> tuple[str, str]:
    """One verdict and cause from all the flags on a number.

    Any sign of a data error wins, then a real change. Within a verdict, the first check in the list
    gives the cause. For a whole state, the verdict covering the most dollars wins.
    """
    cause, code = con.execute("""
        with ranked as (
            select drug, rule_cause, rule_code, dollars_affected,
                row_number() over (partition by drug order by
                    case rule_cause when 'data error' then 1 when 'real change' then 2 else 3 end,
                    list_position($checks, check_name)) as r
            from flags where state = 'IL' and quarter = $q and ($d is null or drug = $d))
        select rule_cause, rule_code from ranked where r = 1
        group by all order by sum(dollars_affected) desc limit 1""", {"q": quarter, "d": drug, "checks": CHECKS}).fetchone()
    return VERDICT[cause], code


def disagree(rule: tuple[str, str], verdict: str, cause: str) -> bool:
    """Whether the rules and the agent name different causes. A rule that says "unclear" names none."""
    if rule[0] == "unclear" or rule[1] == cause:
        return False
    return {rule[1], cause} != {"impossible_values", "duplicate_rows"}  # one SQL check covers both, so the rules can't tell them apart
