# Medicaid Drug Spending Audit Agent

Two agents that audit and explain Medicaid drug spending data. The first works out whether an unusual number is a data error or a real change. The second gives insights only on the numbers the first has approved.

> **Status:** the pipeline, metrics, SQL checks and document library are built. The test cases, agents and report page are not; see [Phases](#phases).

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
    F -->|real change| G[Approved numbers]
    F -->|data error| H[Held back]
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
6. **Audit agent:** starts only when the pipeline has completed, and reviews Illinois only, to keep costs low. Other states' held numbers stay out of the comparisons. Code groups related flags into cases and gathers the basic evidence. The agent investigates each case with SQL first, then the document library, and searches online only as a last resort. Every flagged number gets its own result: real change (approved), data error or unclear.
7. **Insight agent:** tells the story behind the approved numbers, cites its sources and recommends next steps.

**The gate:** approval is per number, so one bad state doesn't block the rest. Numbers with no flags are approved automatically. The insight agent can read only the table of approved numbers. If the pipeline fails, neither agent starts.

**When the insight agent runs:** it starts once the audit agent has finished, even if some numbers are held. The whole run stops, and only the error report is produced, when:
- the pipeline or the audit agent didn't finish
- a main file is missing or has the wrong columns
- less than 90% of spend is approved after the audit (a starting guess)

**Held numbers must not distort approved ones:**
- A total is approved only if enough of the spend behind it is approved.
- Comparisons use the same states in both periods.
- The insight agent is told what is held, but not the values.
- When a person approves a held number, the insight agent runs again.

These rules are code checks, not decisions made by an agent.

## Run it

Needs Python 3.11 and about 3 GB of disk space.

```bash
python3.11 -m venv .venv
.venv/bin/pip install --only-binary :all: -r requirements.txt
.venv/bin/python -m pipeline.run
```

A run downloads only files that changed, keeps every version in `data/raw/`, and builds the results in `data/audit.duckdb`. The first run also reads recent state bulletins, which takes about a minute. Add `--skip-download` to stay offline and use what is already saved. Run the tests with `.venv/bin/python -m pytest`.

| Table | What it holds |
|---|---|
| `metrics_state_drug_quarter` | The core metrics and comparisons. State `XX` is the national total; don't add it to the states |
| `flags` | Odd numbers, with the cause suggested by simple rules |
| `number_status` | The gate: approved, held, or hidden by CMS |
| `revisions` | Changes between file versions (empty until CMS revises a file) |
| `docs.documents`, `docs.pages` | Official notices and their text |
| `docs.flag_documents` | Which notices may explain each flag, best match first |
| `ops.health_findings` | Problems recorded by the file checks |

| Folder | What it holds |
|---|---|
| `pipeline/` | Download, load, health check, document library and the run command |
| `dbt/` | Metrics, SQL checks and the GLP-1 drug list. Check thresholds are in `dbt_project.yml` |
| `tests/` | Planted errors and damaged files |
| `notes/` | What we learned about the data |

## The parts

| Part | Role |
|---|---|
| SQL checks | Find the problem |
| Document collector (code) | Finds and saves official documents that may explain it |
| Audit agent | Investigates, decides the likely cause and writes the error report |
| Insight agent | Tells the story behind approved numbers and recommends next steps |
| Human reviewer | Settles the unclear cases with a short command |

**Rules for the audit agent**
- It can read the data but not change it. Only code updates a number's status.
- Every result needs evidence that code can check. If it is missing, the case becomes unclear.
- It doesn't see the cause suggested by the simple rules, or the list of known oddities in the notes.
- An approval expires if CMS changes the number.
- It looks for a cause in a fixed order, enforced by code:
  1. **The data.** If the numbers show an error, it stops there.
  2. **Saved notices** in the document library, which cost nothing to search.
  3. **Online search**, only if the case would otherwise be unclear and the missing piece is a policy or event. Official sites only, at most two searches per case. Pages it uses are saved to the library and reused.
- A web page can't get a number approved by itself. The data has to agree.
- Each case and each run has a spending limit.

### Models

Both agents start on Claude Haiku 5.5, with the model name kept in a setting. At a rough estimate of one cent per case, a run on the latest quarter costs under $1.

If scoring shows Haiku isn't enough, doubtful cases move up to a stronger model. Code decides which ones:
- the evidence fails the code checks
- the agent and the simple rules disagree
- the number to approve is very large (over $5 million to start)
- the agent says unclear, and more analysis could settle it

A case that is unclear because a document is missing goes to a person, since a stronger model would lack the same document.

Fine-tuning is not planned: there are too few examples, and Haiku already costs very little.

## Data

Checked on December 27, 2026:

| Source | Coverage | Used for |
|---|---|---|
| [State Drug Utilization Data](https://data.medicaid.gov) (CMS) | 2024 to Q2 2026, about 13.2 million rows | Spend, units and prescriptions |
| [National Average Drug Acquisition Cost](https://data.medicaid.gov) (CMS) | Weekly, 2024 to 2026 | Comparing price per unit |
| [Medicaid Drug Rebate Program products](https://data.medicaid.gov) (CMS) | Quarterly snapshots, Q3 2014 to Q3 2026 | Drug names, brand or generic, market and end dates |
| [Medicaid and CHIP enrollment](https://data.medicaid.gov) (CMS) | Monthly, 2013 to August 2026; no Puerto Rico | Telling lower use from fewer people enrolled |
| Official state notices | Ten states watched automatically, from January 2025 | Document library |
| [Illinois Preferred Drug Lists](https://hfs.illinois.gov/medicalproviders/pharmacy/preferred.html) | Every version since March 2025 | Which drugs Illinois prefers, and when that changed |
| News articles | Optional, later | Background for the document library |

Each spending row is one state, drug code, quarter and payment type (fee-for-service or managed care). The data covers the 50 states, DC and Puerto Rico; state code `XX` is the national total, not a state.

**How news is used:** news can suggest a cause and add background, but it can't get a number approved on its own. That takes the data or an official source. Each article is stored with its publication date, and the date must fit the quarter being explained.

**Scope:** GLP-1 drugs. The dashboard focuses on **Illinois**, with all other states as the comparison. All states track Illinois more closely than its neighbors do: the average gap in quarterly GLP-1 prescription changes is 2.8 points, against 4.2 for neighboring states. Notices are used to explain Illinois; the other states supply numbers.

### Document library

This is the retrieval (RAG) part of the project. Code fills the library before the audit agent starts, so every run uses the same documents and every citation points to a saved copy.

1. **Find:** on every run, the script reads each watched state's official notice page and opens new notices that look related to drugs or coverage. Nothing is picked by hand.
2. **Check:** it keeps a notice only if the text is about GLP-1 drugs or weight-loss coverage.
3. **Store:** the file is saved, and its text goes into DuckDB page by page with the state, date and link. If a notice's text changes, both versions are kept.
4. **Match:** each flag is linked to notices from the same state, published from two quarters before the flagged quarter to its end.
5. **Search:** the agent can search by keyword, state and date. Drug lists can be searched too, but they are never matched to flags: a list names every drug, so it would seem to explain everything. A vector database isn't needed for a few dozen documents.

Watched states, set in `pipeline/sources.json`: **DE, GA, IL, KY, MD, MS, NC, NV, OK, SC**.

| Other states | Why they aren't watched |
|---|---|
| CO, LA, MA, ME, MN, NY | The site refuses scripts |
| AZ, CA, HI, PA | The page is built with JavaScript, so a script sees no list |
| AL, TN | The script couldn't connect |
| The rest | No readable list found yet, or not checked |

**Current coverage is low.** In Q2 2026, 10 of the 38 states with flags are watched, and only North Carolina and Nevada have a matching notice. Illinois has none so far. Many watched pages list legal notices and rarely mention GLP-1 drugs.

Only `.gov` sites are used, one page per second, following each site's `robots.txt`. A site that refuses scripts is not worked around. Each run reports which flagged states aren't watched and which pages failed.

If the library has nothing, the audit agent may run a limited online search (planned for phase 4; see [the rules](#the-parts)). If that finds nothing either, the case goes to a person.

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

Ratios are calculated from totals, not by averaging the ratios of individual drugs. Units differ between drugs (milliliters, tablets), so price per unit is compared only among drugs measured the same way.

**Comparisons:** last quarter, same quarter last year (from Q1 2025), before and after an event, other states, and the national average cost.

**Later:** managed care share of spend, and brand vs generic share.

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

**2. Number checks** (`dbt/models/marts/flags.sql`, GLP-1 drugs). Any flag holds the number.

| Check | A number is held when |
|---|---|
| `invalid_values` | It includes a negative, blank or duplicate row, parts that don't add up, or spending without units or prescriptions |
| `zero_spend` | It includes a row with prescriptions but $0 of spending |
| `cost_per_prescription` | A prescription costs under $100 or over $3,000 |
| `price_vs_nadac` | Price is more than 25% from the national average cost |
| `units_per_prescription` | Quantity is more than 40% from the typical state |
| `spend_change` | Spending moved more than 50% and at least $250,000 from last quarter |
| `spend_from_nothing` | Spending of $250,000 or more follows a quarter with none visible |
| `price_change` | The price of the same products moved more than 15% |
| `hidden_rows` | The share of hidden rows rose by more than 30 points |
| `state_prescriptions` | The state's prescriptions for all drugs rose or fell more than 15%. Holds every number in the state with spending this quarter or last |
| `revision` | CMS revised it by more than 10% |

The price, quantity, hidden-row and revision checks skip numbers under $100,000. `price_vs_nadac` and `units_per_prescription` judge size by what the drugs would normally cost, so a price that is far too low can't hide a number from them.

**3. Build tests** (`dbt/tests/`). The run fails if spending is lost between the raw files and the metrics, a number or flag appears twice, or price and volume effects don't add up to the change. A new GLP-1 drug code that isn't in the drug list gives a warning.

## What it delivers

The intended reader is a state Medicaid pharmacy analyst. Each run produces one HTML page with three parts. It opens in any browser and needs no server.

- Each run saves its own page, such as `reports/2026-12-27_2026-Q2.html`, and `reports/latest.html` is always the newest.
- If the data hasn't changed, earlier agent results are reused, so rebuilding the page costs nothing.
- Pages made from the demo copy are labeled "contains planted errors".

### 1. Error report

What needs fixing or attention, sorted by dollars affected. Each finding has a cause, evidence, affected numbers, severity and next step. Data errors are listed separately from unclear cases that need human review.

### 2. Dashboard

Shows Illinois in the latest quarter it has approved numbers for. Q2 2026 is held for now, because prescriptions for all drugs fell 29%, so the charts run through Q1 2026 and the Q2 problem leads the error report. The share of spend approved is always visible, so a partial total isn't mistaken for the full one.

| Chart | Question it answers |
|---|---|
| Headline numbers with change from last quarter and last year | Where do things stand? |
| Line chart of spend by quarter, with events marked | What is the trend, and when did it change? |
| Waterfall from last quarter to this one: price effect, volume effect | Why did spending move? |
| Illinois against the typical state, by drug | Is it just Illinois, or everywhere? |
| Line chart of price per unit against the national average cost | Is the price itself unusual? |
| Stacked bars of spend approved, held and in review | How much can be trusted? |

### 3. Story and recommendations

Shown below the dashboard. The insight agent should add what the charts can't show, not repeat them:

1. **What changed:** the one or two changes that matter most
2. **Why:** the likely cause, linking numbers to coverage notices and news
3. **How it compares:** whether other states or drugs moved the same way
4. **What it means:** why the reader should care
5. **What to do next:** something to check, watch or investigate, or "no action needed"

Figures are calculated in SQL, not by the agent. Every claim about a cause cites a source or is labeled as a possible explanation. Recommendations stay within what the data supports: it leaves out rebates and health outcomes.

## Evaluation

About 30 cases with known answers, kept hidden from the agent:

| Type | Cases | Correct answer |
|---|---|---|
| Errors planted in a copy of the data | 15 | Data error, with the right cause |
| Real changes, such as four states ending GLP-1 weight-loss coverage in January 2026 | 10 | Real change |
| Cases without enough evidence | 5 | Unclear |

Numbers that CMS later revises are added as they appear. Cases are labeled by difficulty, and results are shown for each level:

| Level | Example |
|---|---|
| Easy | Part of a file is missing |
| Medium | Price jumps, but the national average cost moved too |
| Hard | Coverage ended in the same quarter that some rows went missing |

**Scores**

| Score | What it measures | Goal |
|---|---|---|
| Bad approvals | Errors it approved | 0 |
| Correct cause | Right result for the right reason | 80% or more |
| False alarms | Real changes it called errors | Under 10% |
| Sent to a person | Work left for the reviewer | Lower, if the scores above hold |
| Evidence holds up | Code reruns its queries and gets the same figures | 100% |
| Cost per case | Total cost ÷ cases | About 1 cent on Haiku |

Bad approvals matter most, because an approved error ends up in the insights. Scores are reported separately, not blended into one.

**Keeping it fair:** instructions are improved on 15 cases and scored on the other 15. Each case runs three times to check that the answer is stable. With so few cases, small differences between setups don't mean much.

**Comparison:** each setup runs on the same cases, to show what each part adds.

1. Simple SQL rules that name a cause
2. Haiku without documents
3. Haiku with official documents
4. Haiku with documents, doubtful cases sent to a stronger model
5. The same with news added (optional)

**Insight checks:** every figure is correct, the cited source supports the claim, the story adds something the charts don't show, and the recommendation follows from the evidence.

## Phases

- [x] **1. Pipeline:** load the CMS files, build the metrics and flag odd numbers
- [x] **2. Document library:** save, check, match and search official notices; add enrollment. Fully automatic for ten states, plus Illinois's drug lists; coverage of the flags is still low
- [ ] **3. Test cases and scoring:** the 30 cases, the demo copy with planted errors, the hidden answer key and the scoring script
- [ ] **4. Audit agent:** build it on Haiku, score it with and without documents, add the limited online search, and add the stronger model only if needed
- [ ] **5. Insight agent and HTML page:** error report, dashboard, story and recommendations
- [ ] **6. Demo:** plant errors, run everything on the latest quarter and reveal the answer key

News is optional and comes after phase 6.
