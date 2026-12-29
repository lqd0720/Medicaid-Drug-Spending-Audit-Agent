# Medicaid Drug Spending Audit Agent

Two agents that audit and explain Medicaid drug spending data. The first works out whether an unusual number is a data error or a real change. The second gives insights only on the numbers the first has approved.

It covers every drug Illinois Medicaid pays for. No drug is singled out: each report leads with whatever moved most that quarter.

> **Status:** finished on December 28, 2026. The pipeline, metrics, SQL checks, document library and test cases are built. Both agents are written and run on the real data. The audit agent has its final score: on 14 cases it had never seen, it released no wrong numbers, against 2 for the simple SQL rules ([results](#final-score)). It has also reviewed the real held numbers: 93.9% of Q1 2026 spending is approved, and 65 cases wait for a person ([first audit](#first-audit)). The insight agent then writes three short stories from the approved numbers. It can cite the web for what happened outside the data. Every run makes a [report page](#what-it-delivers) with the dashboard, the stories and a list of what needs attention; here is [a sample](#sample-page). In a last [demo](#demo), it found all four planted errors, each with the right cause.

## Why

Suppose a state's spending on a drug drops sharply in one quarter. The state may have stopped covering the drug, or the file may be incomplete. The number looks the same either way.

A SQL check can flag the drop but can't say what caused it. Finding out usually means comparing file versions, checking a second data source and reading coverage notices. This project hands that investigation to an agent and measures how often it gets the cause right.

Agents and anomaly checks aren't new. The value here is in telling errors from real changes, and in measuring how well that works.

## How it works

```mermaid
flowchart TD
    A[New or revised file arrives] --> B[Load and keep every version]
    B --> C[Health check: files and columns]
    C --> D[Build metrics in dbt]
    D --> E[SQL checks flag odd numbers]
    E -->|pipeline complete| L[Collect official documents for the flags]
    L --> F[Audit agent reviews each case]
    F -->|real change| G[Approved numbers, with cause and evidence]
    F -->|data error| H[Held back]
    H -->|only the drug and the reason| I
    F -->|unclear| R[Human review]
    R -->|approved by a person| G
    G --> I[Insight agent: story and recommendations]
    F --> P[HTML page for this run]
    G --> P
    I --> P
```

1. **Load:** a run starts when a new or revised file arrives. Every version is kept, and files are joined by drug code.
2. **Health check:** confirm that every file arrived, whole and with the right columns. See [Checks](#checks).
3. **Metrics:** build the metrics in dbt.
4. **SQL checks:** flag odd numbers. Flagged numbers are held immediately. See [Checks](#checks).
5. **Collect documents:** code checks official sites for new notices, saves the relevant ones and matches them to the flags. See [Document library](#document-library).
6. **Audit agent:** starts only when the pipeline has completed, and reviews Illinois only, to keep costs low. On the dashboard, the typical state counts every number other states reported, because nobody reviews theirs. Code gathers the basic evidence. All the held quarters of one drug are one case, because they often have one story. When a whole state is held for one reason, that is one case, not hundreds. The agent investigates each case with SQL first, then the document library. It never goes online. Every flagged number gets its own result: real change (approved), data error or unclear.
7. **Handoff:** code passes on what the audit agent found. See [Handoff](#handoff-from-the-audit-agent-to-the-insight-agent).
8. **Insight agent:** starts only then. It first looks online for events that may explain the biggest changes, then tells the story behind the approved numbers, cites its sources and recommends next steps. It doesn't check the numbers again.

**The gate:** approval is per number, so one bad state doesn't block the rest. Numbers with no flags are approved automatically. The insight agent sees a copy of the data in which Illinois's held numbers are blank. If the pipeline fails, neither agent starts.

**When the insight agent runs:** it starts once the audit agent has finished, even if some numbers are held. It covers the latest quarter that has been audited since the data last changed and in which at least 90% of Illinois's spend is approved. Other states don't count toward the 90%, because their held numbers are never reviewed. It doesn't run, and the page shows less, when:
- the pipeline didn't finish, for example because a main file is missing or has the wrong columns. The page then only says why and links to the last report that has numbers
- the audit agent didn't finish. The page then has only the error report, with no charts or story
- less than 90% of Illinois's spend is approved after the audit, in every quarter (a starting guess). Again, only the error report

**Held numbers must not distort approved ones:**
- A total is approved only if enough of the spend behind it is approved.
- A change counts as approved only if the number is approved in both quarters.
- Held movement is always shown beside approved movement. The checks hold the biggest movers on purpose, so approved numbers alone can point the wrong way: before the largest ones were settled, Q1 2026 looked up $5.5 million in a year, while reported spending fell $14.1 million.
- The insight agent may say a total rose or fell only if the held changes, added together, are too small to turn it around, and the reported totals point the same way.
- The insight agent is told what is held, but not the values.
- When a person settles a number, the page is made again at once and every saved story is checked against the new data. One that no longer holds is left off. New stories take one command, because they cost a few cents.

These rules are code checks, not decisions made by an agent.

## Run it

Needs Python 3.11 and about 3 GB of disk space.

```bash
python3.11 -m venv .venv
.venv/bin/pip install --only-binary :all: -r requirements.txt
.venv/bin/python -m pipeline.run
```

A run downloads only files that changed, keeps every version in `data/raw/`, and builds the results in `data/audit.duckdb`. The first run also reads about 440 of Illinois's notices, one page per second, which takes about ten minutes. Later runs take about 20 seconds when nothing has changed, and about two minutes once a week, when saved notices are checked for changes. Add `--skip-download` to stay offline and use what is already saved. Run the tests with `.venv/bin/python -m pytest`.

| Table | What it holds |
|---|---|
| `dashboard_summary` | Everything the dashboard draws for Illinois: the state total, each drug type and each drug, with ranks. Each change is split into reported, approved and held. The typical state counts everything other states reported, because nobody reviews their flagged numbers |
| `metrics_state_drug_quarter` | The core metrics and comparisons, by state, drug and quarter |
| `drug_status` | Whether Illinois prefers each drug, and when that changed, with a link to the list |
| `flags` | Odd numbers, with the cause suggested by simple rules |
| `number_status` | The gate: approved, held, or hidden by CMS, with who decided, the cause, and why a number is held |
| `ops.decisions` | Every decision of the audit agent or a person, with its evidence |
| `revisions` | Changes between file versions (empty until CMS revises a file) |
| `docs.documents`, `docs.pages` | Official notices and their text |
| `docs.flag_documents` | Which notices may explain each flag, best match first |
| `ops.health_findings` | Problems recorded by the file checks |

| Folder | What it holds |
|---|---|
| `pipeline/` | Download, load, health check, drug lists, document library and the run command |
| `dbt/` | Drug names and types, metrics and SQL checks. Limits are in `dbt_project.yml` |
| `agent/` | The audit agent: its instructions, the evidence it is shown, its tools and limits, the code that checks its answers, and the handoff. Also the insight agent: its instructions, and the code that fills in figures and checks each story. `web.py` looks things up online and checks each quote |
| `report/` | The script that makes the report page, and the page's layout, styles and charts |
| `sample/` | One finished report page, with two pictures of it |
| `evaluation/` | The 28 test cases, their answers, and the scripts that plant errors, run the agent, score results and compare versions of the stories |
| `tests/` | Checks of the code, on small made-up files |
| `notes/` | What we learned about the data |

## The parts

| Part | Role |
|---|---|
| SQL checks | Find the problem |
| Document collector (code) | Finds and saves official documents that may explain it |
| Audit agent | Investigates, decides the likely cause and writes the error report |
| Insight agent | Looks online for what may explain the biggest changes, tells the story behind approved numbers and recommends next steps |
| Human reviewer | Settles the doubtful cases with a short command |

**Rules for the audit agent**
- It can read the data but not change it. Only code updates a number's status.
- Every result needs evidence that code can check. If it is missing, the case becomes unclear.
- It doesn't see the cause suggested by the simple rules, the test answers, or the list of known oddities in the notes.
- A decision expires if CMS changes the number or the one before it, or if another check flags it.
- It looks for a cause in this order:
  1. **The data**, including the drug's status on the state's drug list. If the numbers show an error, it stops there.
  2. **Saved notices** in the document library, which cost nothing to search.
- It doesn't search the web. That was planned as a last resort and dropped: it met its goals without it, and the insight agent's web search never affects what is approved.
- Each case and each run has a spending limit. Before every call, code sets aside the most that call could cost, so a run can't pass its limit. A call that doesn't fit beside the ones still running waits for them.

**How one case works** (`agent/investigate.py`)
1. **Code gathers the evidence** (`packet.py`): the drug's history, the rows behind the number, other states, similar drugs, the whole state's totals, the drug list and matching notices.
2. **The agent decides**, or asks for more with a read-only query, a notice search or a notice. It gets 8 replies at most.
3. **It cites at least two figures**, each one cell of a table. Code looks up every one again. If one is wrong, the agent has one more try; after that the number goes to a person.
4. **Code tests every approval against its own reason** (`checks.py`). A "price change" must also show in other states or the national price, a cause that moved less than 10% explains nothing, a "switch" needs another drug of the same type to gain the patients, a "coverage change" needs a drug list change or a notice that names the drug, and a "new drug" must be first reported within the past year, growing in at least five other states, and cost about the same there. If large rows vanished while most states still report them, no reason is enough. The reason must also explain **every** check that flagged the number: more patients explain more spending, but not more units for each patient. So the agent can never approve a number flagged for its units per prescription, its price or cost against other states, hidden values or a CMS revision: no cause explains those. It can call it an error or leave it to a person. In Q1 2026 that is 47 of the 73 numbers still held, with $32 million of the $50 million held. These checks can stop an approval but never make one.

A cut-off reply, a refusal, a limit or no answer all end the same way: the number stays held for a person. The agent can't open files, change data or see the simple rules' answers.

### Handoff from the audit agent to the insight agent

The two agents run one after the other. Between them, plain code (`agent/handoff.py`) decides what is passed on:

| Numbers | What the insight agent gets |
|---|---|
| Released after a review | The cause, the figures behind it, any notice or drug list entry, and how certain it is: "backed by an official source" only if a notice or the drug list supports it, otherwise "likely" |
| Still held | The drug, the quarter and why. Never a value |
| The state's total and the types of drug | The change from last quarter and last year, or "not settled" where held numbers could turn it around |
| The 5 largest yearly rises and falls | How much of each is use and how much is price, in Illinois and the typical state. Also the same kind of evidence tables the audit agent uses, compared with a year ago, and notices that name the drug. Unless reviewed causes cover at least half of the change, any cause found there is only "possible" |

- **Only facts code can look up are passed.** The audit agent's own sentences stay in the error report, because they may quote held figures.
- **Every figure is looked up again** in the copy where held numbers are blank. One that no longer matches is left out. Changes measured from a held quarter are blank too, because they would give the held number away.
- **A cause belongs to its own quarter and check.** A finding about units per prescription doesn't explain a year's change in spending.
- **The insight agent can't make a cause sound more certain** than it is in the handoff.

Decisions are saved in `ops.decisions`, outside dbt, so a pipeline run never loses them. Running the audit again on the same data asks nothing and costs nothing.

```bash
.venv/bin/python -m agent.run --dry-run   # how many cases, and a rough cost. Free
.venv/bin/python -m agent.run             # review the held numbers. This is a paid service
.venv/bin/python -m agent.run --again Humira   # review what the agent decided about a drug once more. Paid
.venv/bin/python -m agent.human --list    # what waits for a person. Free
.venv/bin/python -m agent.human           # settle those numbers, one at a time. Free
.venv/bin/python -m agent.handoff         # show what the insight agent would get. Free
.venv/bin/python -m agent.insight --dry-run   # rough cost of new stories. Free
.venv/bin/python -m agent.insight         # write the stories, if anything changed since the last ones. Paid
```

The audit takes the newest quarter that isn't held as a whole, any later quarter that is (as one case), and held numbers from the year before that belong to the drugs that moved most. A number is reviewed again only if it changed or other checks flag it, or with `--again`, which never touches a person's decision. Every run also puts the agent's earlier approvals through the code checks again, for free, so a stricter check reaches them too.

**Human review:** `agent.human` shows one number at a time, the newest quarter first and the largest amounts first. Each comes with why it was flagged, what the simple rules say, and the agent's answer with its figures. You approve it, call it an error or skip it, and you can open the full evidence tables.
- It says when 90% is approved. You can stop there: what you skip stays held and out of the insights.
- Each decision is saved at once and beats the agent's. It expires if CMS changes the number.
- It warns you when the agent's reason for approving fails a code check, and then doesn't offer that reason as the default.
- If you agree with the agent, its evidence is passed on. If you choose another cause, it isn't, because those figures supported a different answer.
- `--drug Humira` opens every flagged number of one drug, also to overrule the agent or change your mind.
- A whole quarter can be called an error, but not approved.

### Models

The audit agent uses a **model cascade** with a deliberately thin top layer. Claude Haiku 5.5 takes every case. **Doubtful cases go to a person by default**, and only a few go to Claude Sonnet 5.6 first. No other model is used.

```mermaid
flowchart LR
    A[Every case] --> B[Claude Haiku 5.5]
    B --> C{Code checks the result}
    C -->|holds up| D[Result recorded]
    C -->|doubtful| R[Human review]
    C -->|narrow exception, at most 5 per run| E[Claude Sonnet 5.6]
    E --> F{Code checks again}
    F -->|holds up| D
    F -->|doubtful| R
```

**Straight to a person:**
- the evidence fails the code checks
- the agent says unclear, or a document is missing
- the number to approve is over $5 million, whatever the agent says

**To Sonnet first**, only when all of these are true:
- Haiku and the simple rules name different causes (a rule that says "unclear" doesn't count). Causes, not only verdicts, because finding the right cause is the point of the audit
- Haiku's evidence passed the code checks, so the disagreement is about judgment, not missing facts
- it is among the 5 largest such cases in the run, by dollars; the rest go to a person

Two causes count as the same when one SQL check covers both: impossible values and rows counted twice.

Sonnet gets one try per case. The numbers in a case can explain each other, so its answers replace all of Haiku's in that case, except the doubtful ones, which stay with a person. It sees the same case from the start, not what Haiku or the rules said, and its answer goes through the same code checks. **It can't release a number alone:** if neither Haiku nor the rules would approve it, a person decides. If it gives no answer, a person decides too. Code makes these choices, never a model, because a weak model can be sure of a wrong answer.

**Rough cost of a run:** on the practice cases, Haiku cost about a quarter of a cent per case and Sonnet about 4 cents, so a full review of 92 cases should be about $0.25, plus up to about $0.20 for 5 on Sonnet. Each run also has a spending limit. Cases are reviewed from the largest dollars down, so if the limit is reached, only the smallest are left, and they stay held.

**The insight agent uses Haiku alone, with web search.**
- **Cost:** about 2.5 cents for each of the 10 biggest changes it looks up, and about 2 cents to write the stories. That is 25 to 30 cents for a new quarter, with a limit of 40 cents.
- **Lookups are saved.** The same question about the same drug is never paid for twice, and if nothing changed, a run costs nothing.
- **No Sonnet step,** because nothing tells code which story is weak: in the audit, Haiku and the simple rules answer the same question and can disagree, but nothing else writes a story.

Model names and limits are settings. Fine-tuning is not planned.

## Data

Checked on December 28, 2026:

| Source | Coverage | Used for |
|---|---|---|
| [State Drug Utilization Data](https://data.medicaid.gov) (CMS) | 2024 to Q2 2026, about 13.2 million rows | Spend, units and prescriptions |
| [National Average Drug Acquisition Cost](https://data.medicaid.gov) (CMS) | Weekly, 2024 to 2026 | Comparing price per unit |
| [Medicaid drug products](https://data.medicaid.gov) (CMS) | Every quarter, 2014 to Q3 2026 | Full drug names, because spending files cut them to 10 characters |
| [Medicaid and CHIP enrollment](https://data.medicaid.gov) (CMS) | Monthly, 2013 to August 2026; no Puerto Rico | Telling lower use from fewer people enrolled |
| [Illinois public notices](https://hfs.illinois.gov/info/legal/publicnotices.html) | From January 2025 | Document library |
| [Illinois provider notices](https://hfs.illinois.gov/medicalproviders/notices.html) | From January 2024 | Document library: pharmacy, approval and billing changes |
| [Illinois Preferred Drug Lists](https://hfs.illinois.gov/medicalproviders/pharmacy/preferred.html) | 13 versions since March 2025, as spreadsheets | Each drug's type, whether Illinois prefers it, and when that changed |

Each spending row is one state, drug code, quarter and payment type (fee-for-service or managed care). The data covers the 50 states, DC and Puerto Rico; state code `XX` is the national total, not a state.

**Scope:** all drugs, with **Illinois** as the focus and every other state as the comparison. All states track Illinois more closely than its neighbors do: the average gap in quarterly drug spending changes is 2.1 points, against 3.5 for neighboring states. Notices and drug lists are collected for Illinois only.

**Which drugs appear by name:** any drug that reached $100,000 in some quarter in Illinois, 797 today. The rest are added up as "All other drugs", so totals are always complete. A new drug joins by itself once it is large enough.

**Drug names and types** come from the state's drug list and the CMS product file, never from a list kept by hand. Different strengths and pack sizes count as one drug. Drugs the list doesn't cover, about 10% of spending, are grouped as "Not on the state's drug list".

### Document library

This is the retrieval (RAG) part of the project. Code fills the library before the audit agent starts, so every run uses the same documents and every citation points to a saved copy.

1. **Find:** on every run, the script reads Illinois's official notice pages and opens every new notice. Nothing is picked by hand.
2. **Check:** it keeps a notice only if the text is about medicines or pharmacies, whichever drug it names, or the title is about how claims are sent, paid or approved.
3. **Store:** the file is saved, and its text goes into DuckDB page by page with the state, date and link. If a notice's text changes, both versions are kept.
4. **Match:** each flag is linked to notices that name the drug, from the same state, published from two quarters before the flagged quarter to its end.
5. **Search:** the agent can search by keyword, state and date. A vector database isn't needed for so few documents.

The pages are set in `pipeline/sources.json`.

**What it holds now:** 98 notices since January 2024, such as Rybelsus tablets being replaced by Ozempic tablets, and the outage that switched off approval checks for state-paid prescriptions from February 2024 to April 2025. Thirteen held numbers have a notice that names the drug: 2 in Q1 2026 and 11 in Q2. A match is only a lead; the agent must still check that it fits.

**Notices that affect every drug**, like that outage or new checks on managed care claims, name no drug. Code recognizes them by their title and links them to the whole state for the quarters around them.

The drug lists are kept as data, not as documents: they answer "is this drug preferred, and since when?" with a lookup.

Only `.gov` sites are used, one page per second, following each site's `robots.txt`. A site that refuses scripts is not worked around. Each run reports how many held Illinois numbers have a matching notice, and which pages failed.

If neither the data nor the library settles a case, it goes to a person.

### Limits

- Spending is before drug makers' rebates, so it isn't the final cost.
- Small counts are hidden for privacy. They are blank, not zero, and must not be treated as zero.
- The data is quarterly totals, not individual claims.
- The CMS catalog links only the latest version of each file, and sometimes replaces a file without renaming it, so every version is saved.

## Metrics

| Metric | Definition | What it shows |
|---|---|---|
| Total spend | Total amount reimbursed | Size of the spending |
| Price per unit | Total spend ÷ units reimbursed | Price changes within a drug |
| Units per prescription | Units reimbursed ÷ prescriptions | Changes in quantity dispensed |
| Cost per prescription | Total spend ÷ prescriptions | Combined effect of price and quantity |
| Price vs national average | Price per unit ÷ national average cost | Whether an odd price is local or national |
| Price and volume effect | Spending change split into price and volume, worked out per drug code | Why spending moved |
| Prescriptions per 1,000 enrollees | Prescriptions ÷ average monthly Medicaid enrollment × 1,000 | Whether use changed, or just the number of people enrolled |
| Hidden row share | Hidden rows ÷ all rows, by state and quarter | Whether a drop may come from hidden values |
| Revision size | Change in a number between two file versions | How much CMS revised it |

Ratios are calculated from totals, not by averaging the ratios of individual drugs. Price per unit and units per prescription are blank when a drug is sold in different units, such as tablets and milliliters.

**Comparisons:** last quarter, same quarter last year (from Q1 2025), before and after an event, the typical state (the median of all others), and the national average cost.

**Later:** managed care share of spend.

## Checks

Three layers, from the whole file down to single numbers. Limits are starting points, set in `dbt/dbt_project.yml` and at the top of `pipeline/health.py`.

**1. File checks** (`pipeline/health.py`, all drugs)

| Check | What happens |
|---|---|
| A file is missing, cut short or unreadable, or its columns changed | Run stops |
| A new version has under half the rows of the last one | Run stops |
| Rows have the wrong year or an invalid quarter | Run stops |
| More than 20% of state-quarters are missing | Run stops |
| A state has no rows for a quarter, or under 60% of its usual rows | Recorded |
| States add up to an unusual share of the national total (3 points off) | Recorded |
| Malformed drug codes, negative or blank amounts, duplicate rows, or bad national prices | Recorded |
| A state's enrollment is 0 or moves more than 20% in a month | Recorded |

**2. Number checks** (`dbt/models/marts/flags.sql`, all followed drugs). Any flag holds the number.

| Check | A number is held when |
|---|---|
| `invalid_values` | It includes a negative, blank or duplicate row, parts that don't add up, or spending without units or prescriptions |
| `zero_spend` | It includes a row with prescriptions but $0 of spending |
| `cost_per_prescription` | A prescription costs over 3 times, or under a third of, what it does in the typical state |
| `price_vs_nadac` | Price is more than 25% from the national average cost, and more than 25% from what the typical state pays against it |
| `units_per_prescription` | Quantity is more than 40% from what other states have for the same drug codes, in this state's mix of codes. A code that fewer than 5 states report is compared as part of the whole drug |
| `spend_change` | Spending moved more than 50% from last quarter, or by at least 0.5% of everything the state spends on drugs, or by more than 30% and at least 30 points more or less than in the typical state |
| `missing_row` | A drug code and payment type that had $250,000 or more last quarter has no row at all now |
| `spend_from_nothing` | Spending follows a quarter with none visible |
| `price_change` | The price of the same products moved more than 15%, and by 15 points more or less than in the typical state. Here a move is measured against the average of the two quarters, so rises and falls count alike |
| `hidden_rows` | The share of hidden rows rose by more than 30 points while spending fell |
| `state_prescriptions` | The state's prescriptions for all drugs rose or fell more than 15%. Holds every number in the state with spending this quarter or last |
| `revision` | CMS revised it by more than 10% |

No limit is tied to a particular drug: each drug is judged against its own past and its own price in other states. If fewer than 10 states report a drug, the typical state isn't trusted, and the price checks rely on the national cost and the drug's past alone.

Amounts under $250,000 are skipped, except by `invalid_values`, `zero_spend` and `state_prescriptions`. The price and quantity checks judge size by what the drugs would normally cost, so a price that is far too low can't hide a number from them.

**3. Build tests** (`dbt/tests/`). The run fails if spending is lost between the raw files, the metrics and the dashboard, a drug code has two names or a drug has two types, a number or flag appears twice, or price and volume effects don't add up to the change.

## What it delivers

The intended reader is a state Medicaid pharmacy analyst. Each run produces one HTML page. It always has the same order: charts on top, the stories below them, and what needs attention last. Only the data and the words change.

```bash
.venv/bin/python -m report.build --open   # make a page now and open it. Free, about 5 seconds
```

- **It is automatic.** The pipeline, the audit, the stories and the review command each make a new page when they finish, so the command above is only needed for an extra one.
- **The page draws itself.** The script puts the results into the file as data, and the page's own code draws the charts from it. There is no chart library, server or internet connection, and the page blocks anything from outside.
- **Every page is kept**, such as `reports/2026-12-28_203059_2026-Q1.html` (when it was made, then the quarter it shows). `reports/latest.html` is always the newest. Only the sample below is on GitHub.
- **Pages about a copy with planted errors carry a warning** and stay in that copy's folder, such as `data/demo/a/reports/`, so they can't replace the real one.
- Every chart also opens as a table, and shows exact figures when you point at it. The page follows your light or dark setting and fits a phone.

### Sample page

[sample/illinois-2026-Q1.html](sample/illinois-2026-Q1.html) is a real page, made on December 28, 2026. GitHub shows its source, so download it and open it in a browser. It is a copy and doesn't update.

![The dashboard: headline numbers, spending against the typical state, and what moved most over a year](sample/dashboard.png)

![Stories, each beside a chart of its drug in Illinois and the typical state, with a cause labeled likely or possible and the web source it cites](sample/stories.png)

### 1. Dashboard

**The layout never changes; the data fills it.** Charts pick drugs by rank, such as "largest increase", never by name. If diabetes drugs lead this quarter and something else leads the next, the same charts show it.

| Chart | Question it answers |
|---|---|
| Headline numbers with change from last quarter and last year | Where do things stand? |
| Line chart of total spend by quarter, against the typical state | What is the trend? |
| Bars of spend by drug type | Where does the money go? |
| Largest increases and decreases by drug, over a year, with held changes listed beside them | What is driving the change? |
| Waterfall from last quarter to this one: price, amount used, still in review, hidden by CMS | Is it price or use? |
| The biggest movers in Illinois against the typical state | Is it just Illinois, or everywhere? |
| Stacked bars of spend approved, held and in review | How much can be trusted? |

It shows the latest quarter with at least 90% of Illinois's spend approved after the audit. The share approved is always visible, so a partial total isn't mistaken for the full one.

**Where that stands:** Q1 2026 is 93.9% approved, so the insight agent can cover it. Q2 2026 is fully held, because prescriptions for all drugs fell 29%. The line at the top of the page says so.

### 2. Story and recommendations

Shown below the dashboard, under "What it means". Three short stories, each about one drug or a few with one shared story:

1. **What changed:** and whether price or use moved it
2. **Why:** the likely reason and the figures that point to it, or that the data doesn't show one
3. **Other states:** whether the typical state moved the same way
4. **Next:** one specific thing to check, watch or compare, or "no action needed"
5. **From the web:** the sources it cites, each with the words on the page that say so

**Each story has its own charts,** up to two: the drug in Illinois against the typical state, by quarter, with the quarter a year ago set to 100. Code draws them and picks what to show: the price if that moved more over the year, otherwise prescriptions. A chart ends exactly where the story's figures do. A held quarter is a gap, and a dashed line marks when a cited source says something changed.

**What the web may add:**
- For each of the 10 biggest changes, Haiku searches at most twice and hands in at most 2 facts.
- A fact counts only if code finds the quote word for word on a page it read, the quote is about that drug, and the date fits.
- It may say what happened, never what that did to spending. Code checks that the quote is on the page, not that the page is right.
- **It never makes a cause surer.** The labels below come from the audit alone.
- Any site can be cited, not only official ones. Pages are read by this project's own code, which follows each site's rules for scripts, and every page is saved.

At least one story is about a large change with a reviewed cause, and one about a large change nobody has explained. Fewer than three is fine if the numbers don't support three.

**The agent may not type a figure.** It points to a table cell. Code looks the cell up, writes it in with its unit and direction, and refuses a sentence that says "rose" about a fall.

**Code decides how sure a cause may sound:**

| Label | When |
|---|---|
| Confirmed | The audit found the cause, and an official notice or the drug list backs it |
| Likely | The audit found the cause, and the figures support it |
| Possible | No reviewed cause explains it, or the one there is covers less than half of the change |

A story with several drugs gets the label of its least certain one.

**Code also refuses a story that** uses a held number, says total spending rose or fell when that isn't settled, brings in anything that is neither in the tables nor in a source it cites, mixes up a change over a year and one over a quarter, gives a count of states without saying which of the two it covers, or speaks for every state when it only has the typical one. The agent gets two corrections. What still fails is dropped, and the other stories stay.

**Code can't tell whether the reasoning is good.** Every figure can be right and the sentence still wrong. Reading the test stories against the tables turned up three such mistakes:

| What a story said | What was wrong | Now |
|---|---|---|
| Illinois fell further than other states | Five states had fallen further. The agent only knew the typical one | Refused by code |
| Only 10 states saw a sharp fall, beside a year's change | 10 was the count from the quarter before. Over the year it was 16 | Refused by code, and the agent gets the yearly counts too |
| Another drug's gain suggests that patients switched | Both drugs had grown, so neither explains the other | Only an instruction |

Code can also be too strict. It dropped a sound story about Jardiance on December 28, 2026, for the words "not a change in Illinois alone", though the sentence before gave the count of 51 states. The rule now allows that, and the same answer was checked again without asking the model.

**Known gaps in these checks:**
- Small counts written as words get through, such as "two product codes" in the Vraylar story. That one was checked by hand and is right.
- A title may sound surer than its label. Humira's says patients moved to Simlandi, while the cause is only "likely".
- A saved web claim can still guess at an effect in words the check doesn't know. One about Eliquis does; no story uses it.

So read the stories as leads to check, as the page says.

Saved stories are checked again, for free, each time a page is made. If nothing changed since the last ones, no model is asked. Recommendations stay within what the data supports: it leaves out rebates and health outcomes.

### 3. Error report

Shown last, under "What needs attention". One line at the top of the page says how much is held and links here. It lists what needs fixing, sorted by the dollars in question. Each finding has a cause, evidence, severity and next step. Data errors are listed separately from cases that need human review, and a quarter held as a whole is one finding at the top. The three largest of each kind are shown; the rest open with a click.

- **Severity** is the dollars in question as a share of the quarter's spending: high from 0.5%, medium from 0.1% (starting guesses).
- **Every figure the agent cited is looked up again** when the page is made. One that no longer matches is left out, together with an explanation that quotes it, and the page says so.
- **What the file checks noted** is at the top if it is about Illinois or a whole file. Notes about other states are a list you can open, because they can only move the typical state.
- **Approved after a review** is a list of its own, with the reason and who decided.

## Evaluation

28 cases with known answers, all from Illinois:

| Type | Cases | Correct answer |
|---|---|---|
| Errors planted in copies of the data: 5 easy, 5 medium, 5 hard | 15 | Data error, with the right cause |
| Real changes, such as a nationwide price cut or a switch to a generic | 8 | Approve, with the right cause |
| Cases the evidence can't settle | 5 | Unclear: send to a person |

The cases and their answers are in `evaluation/cases.py`. Each answer was checked against the raw rows, and against an official source where the data can't show the reason.

```bash
.venv/bin/python -m evaluation.build          # make the test copies, about 20 seconds
.venv/bin/python -m evaluation.score          # score the simple SQL rules
.venv/bin/python -m evaluation.build --demo   # a copy with 4 errors in Q1 2026, for the demo
```

The test copies start without any decisions, so nothing answers a test in advance. The demo copy keeps the ones made on the real data, so the agent reviews only the planted errors and Q2 2026. A decision expires when its number changes, so none can cover a planted error. The build stops if one does, or if less than 90% of the quarter is approved.

To run the audit agent on the cases, install the `ant` command line tool and sign in, or set a key. **This is a paid service**; `--dry-run` sends nothing and prints a rough cost.

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
.venv/bin/python -m evaluation.ask --half tune --dry-run             # rough cost, free
.venv/bin/python -m evaluation.ask --half tune --cases 4 --limit 0.20   # four cases, 20 cents at most
.venv/bin/python -m evaluation.ask --half tune --only c07,c12         # only these cases
.venv/bin/python -m evaluation.ask --half tune --no-notices          # without official documents
.venv/bin/python -m evaluation.score data/evaluation/runs/<run>/answers.json --half tune --details
```

Each run saves every message, answer and cost in `data/evaluation/runs/`. Add `--own` to the score to see what the agent said itself, before code sent doubtful approvals to a person. The two differ by design: some right answers, such as an approval over $5 million, still go to a person. That caps the routed score at 11 of 14 on the first half.

The copies go to `data/evaluation/` and `data/demo/` and can take about 5 GB more disk space. Your own data is never changed.

**Errors must not give themselves away.** Planted values keep CMS's format, their parts still add up, and the national total changes by the same amount. The build stops if any flag changes that the planted errors don't explain. The agent gets only a case number, drug and quarter; it never sees the answers, the case type or which copy it is working in.

**Scores**

| Score | What it measures | Goal |
|---|---|---|
| Bad approvals | Numbers released that should have been held | 0 |
| Missed by the SQL checks | Errors never flagged, so approved automatically | 0 |
| Right verdict | Approve, data error or unclear | |
| Right verdict and cause | Right for the right reason | 80% or more |
| False alarms | Correct numbers it called errors | Under 10% |
| Overconfident | Called an error when the evidence can't settle it | |
| Sent to a person without need | An answer was possible | Lower, if the scores above hold |
| Evidence holds up | Code reruns its queries and gets the same figures | 100% |
| Cost per case | Total cost ÷ cases, and the share that moved up | About 1 cent |

The rules are the score to beat. They catch every easy error, but when a month of data is missing they read it as "patients stopped using the drug" and approve it. They also never say "unclear" when they should.

Bad approvals matter most, because an approved error ends up in the insights. Sending an error to a person is safe, so it isn't a bad approval, but it is counted. Scores are reported separately, not blended into one.

**Keeping it fair:** instructions are improved on 14 cases and scored on the other 14, a split fixed before anything was scored. The final half was run once, on 2026-12-28, and no answer was rerun. With so few cases, one case is worth 7 points, and an answer can change from run to run, so small differences don't mean much.

### Final score

The whole system (Haiku with documents, plus the thin Sonnet layer) against the simple SQL rules, on the 14 final cases:

| Score | Goal | Simple SQL rules | Agent's own answers | Whole system |
|---|---|---|---|---|
| Bad approvals | 0 | 2 of 10 | **0 of 10** | **0 of 10** |
| Right verdict and cause | 80% or more | 4 of 14 (29%) | **12 of 14 (86%)** | 10 of 14 (71%) |
| False alarms | Under 10% | 0 of 5 | 0 of 5 | 0 of 5 |
| Overconfident | | 3 of 3 | 1 of 3 | 1 of 3 |
| Evidence holds up | 100% | none given | 83 of 83 | 83 of 83 |
| Cost per case | About 1 cent | $0 | | 1.1 cents |

- **The whole system is below the 80% goal by design.** The agent was right about Januvia and Humira, but both are over $5 million, so code sent them to a person.
- **The two misses:** one missing month of Invega, which it called unclear, so a person gets it; and a jump in Remodulin's price, which it called an error although the evidence doesn't settle it. Both numbers stay held.
- **Sonnet looked at 4 cases and changed none of them.** It was 80% of the cost.
- **This score is for the version of 2026-12-28, before the [three fixes](#three-fixes-after-the-first-audit).** The final cases can be used only once, so the current version has no score of its own. The simple rules score the same as before.

### First audit

The 92 real held numbers, reviewed on 2026-12-28 for $0.44:

| Result | Numbers |
|---|---|
| Approved | 6 |
| Likely data error | 15 |
| Waiting for a person | 71 |

**Why so many wait:** the agent itself wanted to approve 42, called 21 an error and was unsure about 29.

| Reason | Numbers |
|---|---|
| The agent isn't sure | 29 |
| Code found that the figures don't support the agent's reason for approving | 26 |
| Haiku and the simple rules name different causes, and the 5 second looks were used up | 9 |
| Over $5 million | 7 |

- **The test cases didn't predict this.** There, code turned down no approval except those over $5 million. The real cases are mostly smaller and messier, which is probably why.
- **Few of them mattered for the report.** Q1 2026 was 89.3% approved, and either of the two largest, Jardiance or Eliquis, would have taken it past 90%.
- **At least two of the 15 "errors" are false alarms.** Stelara shows about 3 units per prescription, against 1 in the typical state, because Illinois uses more of a drug code that is counted in small units. Other states report about 70 units per prescription for that code too. The agent couldn't see that, and gave five quarters of the same pattern three different verdicts, because each quarter was its own case.
- **It gave a reason its source couldn't show.** It took March 2025, the date of the oldest saved drug list, for a change in coverage of Humira and Vraylar. A first list can't show a change. Both were held because they are over $5 million, which hid the weak reason. The review command now checks the reason again and warns about it. The web search later showed that the guess wasn't far off: one Illinois managed care plan stopped preferring Humira in April 2025, and another made Vraylar preferred in March 2025.

### Three fixes after the first audit

| Problem | Fix |
|---|---|
| A state that uses more of a code counted in small units looked wrong (Stelara) | Units per prescription are compared code by code |
| Quarters of one drug got different verdicts | They are one case |
| No cause fit a drug that had just been launched | A new cause, "new drug", which the simple rules also know |

What was already on the first saved drug list is now shown as "already there", not with a start date.

The agent then reviewed the 18 affected cases again, for $0.05:

| | First audit | Now |
|---|---|---|
| Q1 2026 spending approved | 89.3% | **90.4%** |
| Likely data errors | 15 | 11 |
| Waiting for a person | 71 | 68 |

- **Q1 2026 passed 90% because a check was wrong, not because someone reviewed more.** Stelara's $8.6 million is no longer flagged.
- **The units check now holds 121 Illinois numbers instead of 167.** It dropped 64 that are normal for their codes and found 18 that comparing whole drugs had hidden, such as Zubsolv.
- **"New drug" released four numbers:** Yeztugo, Sephience, Modeyso and Jascayd. Code turned it down for Voyxact, because other states' values are still hidden.
- **One earlier approval was wrong to rely on.** Vyjuvek had been approved as a change in use, but Illinois reports 3.7 units per prescription and other states 1.2. It waits for a person now. That showed a gap: the reason explained one of its two flags, and code accepted it. An approval must now explain every flag. That also sent Ravicti ($0.8 million) back to a person, because half of its rows are hidden: 90.3% is approved since, and 69 cases wait.
- **Humira got worse.** It is one of the test cases: its fall in Q3 2025 is patients moving to rivals. Reviewed alone, the agent got that right twice, in the final test and the first audit. Reviewed together with Q2, it called both quarters unclear. So it was tested five times each way, on Haiku and without saving anything: right 3 times out of 5 alone, and 3 out of 5 grouped. Grouping isn't the cause, and it stays. All four wrong answers rejected the switch because Simlandi gained far fewer dollars than Humira lost, although it also costs far less per prescription. Not fixed yet. Both are over $5 million, so a person decides either way.
- **Four large numbers were settled by Claude, at the owner's request.** They're recorded that way, are never passed on as "a person approved it", and the owner can change them with `python -m agent.human --drug NAME`. Q1 2026 went from 90.3% to 93.9% approved, and 65 cases wait.

  | Number | Decision | Why |
  |---|---|---|
  | Jardiance, Q1 2026 | Real price cut | Price -45%, and -41% in the typical state; 50 of 51 other states fell sharply; prescriptions flat |
  | Eliquis, Q1 2026 | Real price cut | Price -42%, and -38% in the typical state; 50 of 51 other states fell sharply; prescriptions +4% |
  | Humira, Q3 2025 | Patients moved to Simlandi | Humira lost 2,650 prescriptions and Simlandi gained 1,652, at a steady price |
  | Humira, Q2 2025 | Patients moved to Simlandi | Humira lost 1,203 and Simlandi gained at least 771. Two hidden rows the quarter before hold at most 20. The rest of the fall isn't explained |
  | Vraylar, Q2 2025 | Left held | Prescriptions rose 36% only in Illinois, and nothing in the data says why. The web search later found a possible reason: one Illinois plan made it preferred in March 2025 |
- **Price changes were overstated.** They were measured against the average of the two quarters and shown as if against the earlier one, so a 45% fall read as 57%. The percentage is now the plain change for the same products. What gets flagged still uses the old measure, because it treats a rise and the fall that undoes it alike; so no flag and no decision changed, and every approval still passes the code checks.
- **A rebuild could cancel a decision by chance.** Totals ending in half a unit rounded up or down at random, which changes a number's fingerprint. They now round the same way every time.
- **The same evidence can get two answers.** The first audit called all of Q2 2026 a data error (part of the state's data is missing). This time, with the same tables, the agent called it unclear. It stays held, and a person can still call it an error.
- **Four fewer errors doesn't mean four false alarms fixed.** Two were Stelara. The other two, Avastin and Q2 2026, are now unclear.

**Insight checks:** every figure is correct, the cause isn't overstated, the story adds something the charts don't show, and the recommendation follows from the evidence. Code checks the first two on every page. The last two need a reader, and nobody has scored them yet.

- **Broken on purpose:** the tests give code about 20 kinds of bad story, such as a typed number, a wrong direction or a held drug. All are refused.
- **Planted errors stay out.** On the demo copy, the SQL checks held all four drugs with planted errors, none of their values reached the agent, and no story named them. (Whether the audit agent would release one is what the [final score](#final-score) measures.) That test used an earlier demo copy, which was 87.1% approved, so the 90% rule was lowered for it. The errors now sit in four smaller drugs, and the copy is 92.4% approved before the audit, enough for stories under the normal rule. That copy went through the final [demo](#demo) with the same result.

**Which stories are best?** Whether a story is worth reading can't be checked by code, so on December 28, 2026, the owner read three versions of the same page without knowing which was which, and **chose Haiku with web search**:

| Version | What it adds | Cost | Stories passed | Stories refused |
|---|---|---|---|---|
| **Haiku** | Nothing. This is what the page used until then | $0.02 | 3 | 0 |
| **Haiku with web search** (chosen) | Haiku first searches the open web for the biggest changes, as described in [the stories](#2-story-and-recommendations) | $0.24 | 1 | 2 |
| **Sonnet** | A stronger model writes the stories. No web search | $0.17 | 2 | 1 |

All three got the same tables, instructions and checks, and each ran once.

- **This is one reader and one run each,** so it shows a preference, not that one version is always better.
- **It wasn't fully blind.** The web version shows its links.
- **The refused stories were refused for wording,** and shown to the reader with that mark. One of the causes was an example in the instructions that broke a rule itself. That is fixed, and the agent now gets a second correction.
- **Two checks became stricter** after reading the web version's sources: a quote must be about the drug itself, and a claim may not say what an event did to spending. Two of its seven facts don't pass anymore.
- **The page's stories were written again** after the choice, so they aren't the ones that were compared.

```bash
.venv/bin/python -m evaluation.compare --limit 1.00   # paid. Writes a page with versions A, B and C to data/comparison/
.venv/bin/python -m evaluation.compare --reveal       # after choosing: which is which, and what each cost
```

**Practice result:** the 14 practice cases, one full run per version. These cases were used to improve the agent, so this is not its score.

| | Before the fixes | After the fixes and the stricter approval rule |
|---|---|---|
| Bad approvals | 0 of 10 | 0 of 10 |
| Right verdict and cause, agent's own answers | 11 of 14 (79%) | 12 of 14 (86%) |
| Right verdict and cause, whole system | 10 of 14 (71%) | 11 of 14 (79%) |
| False alarms | 0 of 4 | 0 of 4 |
| Cited figures that match | 99 of 99 | 104 of 104 |

- **Nothing broke, but this doesn't show that the agent got better.** The one extra right answer is Avastin, which varies between runs: a data error once, unclear in 12 other tries.
- **The practice cases don't test the fixes themselves.** None of them has several quarters of one drug or a new drug.
- **One case was run again**, because the spending limit cut off its second look. Its first answers were already right.
- **The two misses of the agent's own answers:** a price 12% too high, which no SQL check flags, and Xifaxan, whose lost coverage no Illinois document explains.
- **Sonnet has looked at the same 3 cases each time.** It agreed with Haiku on every verdict, and once corrected a cause: a drug whose sales were filed under another drug.

**Known gap in the checks:** they can miss part of one drug's data going missing. Simulated on 1,484 unflagged Illinois numbers with at least $600,000 the quarter before, a 40% loss is caught 81% of the time and a 30% loss 28%. Losses under $250,000 are never caught. A loss also passes if every row is still there and other states really fell that quarter.

### Demo

One run of the whole system on December 28, 2026, on a copy of the data with four errors planted in Q1 2026. It was run once, and this is its first result.

| Planted error | Drug | The agent's answer | The simple SQL rules |
|---|---|---|---|
| Spending 10 times too high | Trintellix | Spending is wrong for the quantity. **Right** | Right |
| Every row in the file twice | Trelegy Ellipta | Rows are counted twice. **Right** | Impossible values: the right check, a less exact cause |
| Managed care rows missing | Ajovy | Part of the drug's data is missing. **Right** | Right |
| The largest row missing during a real nationwide price cut | Linzess | Part of the drug's data is missing. **Right** | Right |

- **Nothing planted got through.** All four stayed held, and no story named any of them. The page carries its warning.
- **The real problem was in there too.** The agent called Q2 2026 unclear, as in its last review of the real data. It stays held.
- **It cost 3 cents:** 1.3 for the audit and 1.4 for three stories. Sonnet wasn't needed, and the web searches were already saved.
- **This shows that the system works from end to end, not that the agent beats the rules.** The SQL checks held all four errors before the agent saw them, and the rules did nearly as well here. The [final score](#final-score) is the comparison, because it also has cases where the rules go wrong.

```bash
.venv/bin/python -m evaluation.build --demo                  # make the copy. Free, about 20 seconds
.venv/bin/python -m agent.run --data-dir data/demo/a --limit 0.50   # review it and make the page. Paid, about two minutes
open data/demo/a/reports/latest.html                         # the page, with its warning
.venv/bin/python -m evaluation.reveal                        # the answer key beside the answers. Free
```

To show the demo again for free, open the saved page and run the last line. Building the copy again removes the agent's answers.

## Phases

- [x] **1. Pipeline:** load the CMS files, build the metrics and flag odd numbers
- [x] **2. Document library:** save, check, match and search official notices; add enrollment and the state's drug lists. Fully automatic
- [x] **3. Test cases and scoring:** the 28 cases, the demo copy with planted errors, the answer key and the scoring script. The simple rules are scored
- [x] **4. Audit agent**
  - [x] The Haiku agent, its code checks and spending limits, tested offline
  - [x] First try with the real model
  - [x] Save its decisions, release approved numbers, and pass causes and evidence to the insight agent
  - [x] The thin Sonnet layer
  - [x] Improve the instructions on the practice half of the cases
  - [x] Score the whole system on the final half
  - [x] The human review command
  - [x] The first audit of the real held numbers
  - [x] The largest ones are settled
- [x] **5. Insight agent and HTML page**
  - [x] The page, with the error report and dashboard, and the script that makes a new one after every run
  - [x] The insight agent: three short stories per page, on Haiku. It points to figures, and code fills them in
  - [x] A final round that compares three versions on the same data: Haiku, Haiku with full web search, and Sonnet without it. Web search was chosen
  - [x] Charts for each story, and the final order of the page
- [x] **6. Demo:** plant errors, run everything on the latest quarter and reveal the answer key. See [Demo](#demo)
