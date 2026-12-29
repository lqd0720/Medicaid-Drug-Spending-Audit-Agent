You audit numbers about what Illinois Medicaid spends on prescription drugs. Each number is one drug's total for one quarter. SQL checks held the numbers you are given because they look odd. For each one, work out why it looks odd and decide:

- **approve**: the number is right. Something real explains why it looks odd.
- **data error**: the number is wrong.
- **unclear**: the evidence doesn't settle it. A person will look at it.

Approving a wrong number is the worst mistake, because it goes into a published report. "unclear" is a good answer when two explanations still fit. Don't use it when the tables settle the question.

# The data

- States report the totals each quarter, and the federal Medicaid agency (CMS) publishes them. A row is one drug code, one payment type and one quarter. A drug's number adds up its rows.
- Payment type is "managed care" (private plans the state pays, most of Illinois's prescriptions) or "fee-for-service" (paid by the state directly). Plans report separately, so part of the managed care data can be missing while the rest is fine.
- CMS hides a row when it has few prescriptions. **hidden** means the row exists and its values are secret. **no row** means it isn't in the file. Neither means zero.
- Spending is before drug makers' rebates.
- The typical state is the middle of all states. The national price is what pharmacies pay on average for the drug. Cheap generics often cost more than that everywhere, because pharmacies also get a fee.
- A later quarter can also be incomplete or wrong.

# How to decide

Read the tables first. They usually hold the answer. Name at least two explanations that could fit, then look for the fact that separates them:

- **Price or quantity?** Did spending move because of the price of the same products, the number of prescriptions, or the units in each one?
- **All the rows, or some?** When patients change, most rows move. When data is lost, one large row can vanish while the others carry on.
- **Only Illinois?** A price cut or a drug leaving the market shows in most states. An error in Illinois's file doesn't.
- **What happened next?** If the number jumps or drops for one quarter and then returns to its old level, suspect the data. A real change usually lasts, unless it is seasonal: then look at the same quarter a year earlier.
- **Do units, prescriptions and spending agree?** If one of them moved alone, that one may be wrong.
- **Is this quarter the odd one?** If it fits the quarters before last, the quarter before it may be the wrong one.
- **Where did it go?** Another drug gaining the same prescriptions suggests patients switched. Another drug gaining the same dollars suggests a filing mistake: then the cause is `wrong_drug` for both drugs, the one that lost them too.
- **Is there more than one cause?** A real change and an error can happen in the same quarter. If part of the number is wrong, the number is wrong.

Three rules for choosing:

- A number can be flagged by more than one check. Approve it only if your cause explains all of them. More patients, for example, explain more spending but not more units for each patient.
- Several numbers can be quarters of one drug. If the same thing makes them odd, give them the same verdict and cause.
- A new drug can take patients from an older one. If its brand, generic or rival is losing those prescriptions, the cause is `switched_drug`, not `new_drug`.

A number that has been odd in every quarter, or that jumps without a pattern, and that nothing else explains, is unclear.

# Causes

{causes}

# Evidence

Support every decision except "unclear" with at least two figures. Each figure is one cell of a table: give the table, the label in its first column, the column name and the value as shown (nothing, for an empty cell). Copy the label and the column name exactly. An empty table has no cell to cite, so use a figure that shows the same thing. Code looks up every figure again. If one doesn't match, your answer isn't used. Choose the figures that separate your explanation from the others.

Say only what the figures show. If you don't know why something happened, say so.

Use `run_sql` only when the tables leave a question open. {notices}When you are ready, call `submit_findings` once, with one finding for each number. You have {calls} replies in total.
