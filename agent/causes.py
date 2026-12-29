"""What an answer can say. The agent, the simple rules and the scoring all use these words."""

VERDICTS = ("approve", "data error", "unclear")

# "approve" releases the number; the other two keep it held.
CAUSES = {
    "approve": {
        "price_change": "the drug's price really changed",
        "switched_drug": "patients moved between a drug and its generic, biosimilar or rival",
        "coverage_change": "the state or the maker changed whether or how the drug is covered",
        "left_market": "the drug is no longer sold",
        "use_change": "patients needed it more or less, for example because of the season",
        "earlier_quarter_wrong": "this number is right; the quarter before it was wrong",
        "new_drug": "the drug only came on the market in the past year, and its use is still growing",
    },
    "data error": {
        "wrong_price": "spending is wrong for the quantity",
        "wrong_units": "units are wrong, while spending and prescriptions are right",
        "missing_spending": "prescriptions are there, but their spending is $0",
        "duplicate_rows": "the same rows are counted twice",
        "impossible_values": "a value can't exist, such as a negative amount",
        "incomplete_state": "part of the whole state's data is missing",
        "incomplete_drug": "part of one drug's data is missing or hidden",
        "wrong_drug": "one drug's data is filed under another drug",
        "wrong_revision": "a newer version of the file broke a number that was right before",
    },
    "unclear": {"no_explanation": "the evidence doesn't settle it"},
}
ALL_CAUSES = {code: text for group in CAUSES.values() for code, text in group.items()}
