# Pipeline notes

What we learned about the data while building the pipeline. The general notes are also a source for the audit agent, so each one says what was seen, when, and what it means. The agent must not see the last section, because it hints at the answers.

## CMS files

**CMS replaces files without renaming them** (seen 2026-12-27). The 2024 and 2025 spending files are named `updated11242026` and the catalog says they changed on November 24, but the server shows they were replaced on December 7. A version is therefore identified by its contents (SHA-256), not its name or catalog date.

**State code `XX` is the national total, not a state** (seen 2026-12-27). Adding it to the states would roughly double spending. It comes to 7 to 9% more than the sum of the states, which fits states hiding more small counts than the national rows do. If that gap widens in one quarter, state rows may be missing.

**About half of all rows are hidden** (6.66 of 13.25 million). Every hidden row has blank units, prescriptions and spend. Blank means unknown, not zero.

**Some rows report prescriptions but $0 of spending**: 35,815 visible rows across all drugs. It is a recurring pattern in the files, so it is treated as doubtful rather than impossible. No row has a negative amount, spending without prescriptions, or parts that don't add up to the total.

**Some drug names contain commas**, such as `"IMFINZI, 1"`. DuckDB's automatic CSV detection missed the quoting, so it is set explicitly. Spending files also cut drug names to 10 characters, and 40,375 drug codes appear under more than one spelling. Drugs are therefore matched by code, and full names come from the CMS product file. 3,038 codes aren't in that file and keep their most common short name.

**The enrollment file lists every month twice**, an early figure (`P`) and an updated one (`U`). The updated one is used when it exists. Puerto Rico is not in the file, so its per-person metric is blank. So is the national total's, because dividing it by a sum without Puerto Rico would be misleading.

**An enrollment of 0 means the state couldn't report.** Rhode Island shows 0 for December 2024, with the footnote "Unable to Provide Data due to System Limitations". It is treated as missing, so the per-person metric is blank for that quarter.

**A state's total usually moves only a few percent a quarter.** Prescriptions for all drugs rose or fell more than 15% in 43 of 468 state-quarters. A big move often reverses the next quarter. The checks hold every number in such a quarter, because the rows can all be there while the amounts inside them are incomplete.

## State websites

Checked 2026-12-28.

- **Illinois's public notices** can be read by a script. Each year has its own page. Six notices since January 2025 are about medicines or pharmacies; most of the rest concern other services.
- **Illinois also publishes its Preferred Drug List** as a spreadsheet, with an archive back to March 2025. A list says whether each drug is preferred, not preferred or needs approval first. It is dated by when it takes effect, and stays in force until the next one. The layout changed in April 2026 from one status column to three, and one file uses a rare Excel format; the script reads both. A status seen in the first list may be older than that list.
- **Other states** aren't collected, because only Illinois is reviewed. If that changes: DE, GA, KY, MD, MS, NC, NV, OK and SC have a list a script can read (the settings are in the Git history). AZ, CA, HI and PA need a browser. CO, LA, MA, ME, MN and NY refuse scripts.
- **Illinois also has a provider notices page** (`hfs.illinois.gov/medicalproviders/notices`), with pharmacy and billing notices. The page loads its table from a data file whose address is in the page, so the script reads that file. The date comes from the table, because titles often name another date. The site puts its menus inside the main part of the page, so only the article is kept; otherwise every notice would seem to be about pharmacies.
- **No federal page covers every state.** Medicaid.gov lists state plan changes but refuses scripts. The FDA drug shortage list and the Federal Register are open to scripts; neither covers state coverage decisions, and neither is used.
- **A notice often has two dates**, when it was published and when the change starts. The library uses the publication date and skips dates that follow the word "effective".

## Drug names and prices

**A drug is one name, whatever its strength or pack.** The name comes from the state's drug list when it is there, and otherwise from the CMS product name, cut before the strength. A brand and its generic are separate drugs, so a switch from one to the other shows as a fall and a rise.

**Units can't always be added up.** Some drugs are sold as both tablets and injections. Their price per unit and units per prescription are blank; spending, prescriptions and cost per prescription still work.

**Different strengths have different prices per unit.** Price changes are worked out per drug code, so patients moving to another strength count as volume, not price.

**Cheap generics cost more than the national average price in every state**, because pharmacies are also paid a fee for each prescription. A high ratio is a warning only when other states don't show it too.

**The national average price covers about 74% of Illinois's spending.** Codes without one are left out of the price comparison but still count toward spend.

## Known oddities to investigate (not for the agent)

- **Illinois, Q2 2026:** prescriptions for all drugs fell 29% (5.47 to 3.87 million). Managed care fell 31%, but prescriptions paid directly by the state and enrollment fell only 2%. Every row type is there and the fall is similar across drugs. Likely missing managed care data; not confirmed. One lead: from April 23 to June 18, 2026, Illinois's managed care plans [switched on new claim checks](https://hfs.illinois.gov/medicalproviders/notices/notice.prn260408a.html) one by one, which reject claims with a wrong member number. The timing fits, but the notice doesn't mention pharmacy claims.
- **Illinois, Humira:** spending fell $37.3 million (87%) in the year to Q1 2026, against 21% in the typical state. Most of it is a switch to biosimilars: in Q3 2025 Humira lost 2,650 prescriptions while Simlandi and adalimumab-adbm gained 1,928, at a much lower price. The drug lists prefer those two, with approval, and not Humira.
- **Illinois, Jardiance, Q1 2026:** spending fell $16.4 million. The price of the same products fell 57%, and 51% in the typical state, and the national average cost fell from $20.13 to $11.20 a tablet, so it is a nationwide price cut. Eliquis fell the same way that quarter, and Januvia in Q1 2025.
- **Illinois, Xifaxan, Q4 2025:** rows disappear completely after about $3.8 million a quarter. Its maker left the Medicaid Drug Rebate Program on October 1, 2025, so Medicaid stopped covering it ([Maine](https://www.maine.gov/dhhs/oms/providers/provider-bulletins/discontinuation-coverage-xifaxan-rifaximin-2025-09-18), [North Carolina](https://medicaid.ncdhhs.gov/blog/2025/10/09/discontinuation-coverage-xifaxan-rifaximin)). No Illinois notice is in the library.
- **Illinois, hospital-given cancer drugs, Q4 2024:** fee-for-service prescriptions for Keytruda, Opdivo, Darzalex Faspro, Enhertu and Tecentriq, added together, tripled from 412 to 1,252, then fell back to 833. One lead: a [July 2024 notice](https://hfs.illinois.gov/medicalproviders/notices/notice.prn240715a.html) says hospital chemotherapy claims back to August 2023 would be adjusted, but not when.
- **Illinois, state-paid prescriptions, 2025:** they fell 27% from Q1 to Q3 2025 (495,000 to 363,000), while managed care fell 2%. Approval checks for state-paid prescriptions were off from February 2024 and [came back on April 29, 2025](https://hfs.illinois.gov/medicalproviders/notices/notice.prn250422a.html). The timing fits; not confirmed.
- **Illinois, Hemlibra, Q4 2025:** the jump is mostly rows that were hidden or reported $0 the quarter before.
- **Illinois, Stelara:** 3 units per prescription, against 1 elsewhere, because its IV vials are counted in milliliters. No longer flagged since units are compared per drug code.
- **Other states, Q2 2026:** the same kind of all-drug fall in NJ (44%), ME (36%), PA (33%), KS (32%), NV, KY, OH, MN, CA, IA and IN (15 to 18%). Late reporting is one possible cause.
- **Illinois, Trulicity and Ozempic:** Illinois uses about four times the typical state's Trulicity per person and a sixth of its Ozempic injections (Q1 2026). This fits its drug lists: in every version since March 2025, Trulicity is preferred and Ozempic injections are not.
- **Minnesota, Q2 2024:** fee-for-service rows fell to 19% of the state's median. Likely missing data; not confirmed.
- **Delaware, Wegovy, Zepbound, Mounjaro and Saxenda:** price is 0.5 to 17% of the national average cost. Zepbound adds up to $0.4 million over 10 quarters, against about $23 million at the national price. Cause unknown.
- **Hawaii, 2024:** most GLP-1 (diabetes and weight-loss) drug prices are 30 to 70% of the national average cost, and Wegovy and Zepbound sometimes show prescriptions with $0 of spending. Cause unknown.
- **Puerto Rico, Q1 2026:** Zepbound rows disappear completely after $9.9 million of weight-loss GLP-1 spending the quarter before. Cause unknown.
- **California, Rybelsus:** about 45 tablets per prescription, against about 31 in other states, in most quarters. Steady over time, so it may be a real dispensing pattern even though the simple rule calls it a data error.
- **Oklahoma, Q2 2024:** Trulicity and Ozempic prices rose 26 to 29% and fell back the next quarter. Cause unknown.
- **California, New Hampshire, Pennsylvania and South Carolina, Q1 2026:** spending on weight-loss GLP-1 drugs fell 67 to 95%. This fits the January 2026 coverage changes. The library has no notices from these states, because their sites can't be read by the script or list nothing on it.
- **North Carolina, Wegovy injection, Q4 2025:** spending fell 93%, then recovered to $107.8 million by Q2 2026. This fits state bulletins: weight-loss coverage [ended October 1, 2025](https://medicaid.ncdhhs.gov/blog/2025/09/05/nc-medicaid-change-coverage-glp-1-weight-management-medications) and was [reinstated in December](https://medicaid.ncdhhs.gov/blog/2025/12/19/nc-medicaid-reinstitute-coverage-glp-1s-weight-management).
