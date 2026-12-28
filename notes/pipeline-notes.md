# Pipeline notes

What we learned about the data while building the pipeline. The general notes are also a source for the audit agent, so each one says what was seen, when, and what it means. The agent must not see the last section, because it hints at the answers.

## CMS files

**CMS replaces files without renaming them** (seen 2026-12-27). The 2024 and 2025 spending files are named `updated11242026` and the catalog says they changed on November 24, but the server shows they were replaced on December 7. A version is therefore identified by its contents (SHA-256), not its name or catalog date.

**State code `XX` is the national total, not a state** (seen 2026-12-27). Adding it to the states would roughly double spending. It comes to 7 to 9% more than the sum of the states, which fits states hiding more small counts than the national rows do. If that gap widens in one quarter, state rows may be missing.

**About half of all rows are hidden** (6.66 of 13.25 million). Every hidden row has blank units, prescriptions and spend. Blank means unknown, not zero.

**Some rows report prescriptions but $0 of spending**: 35,815 visible rows across all drugs, seven of them for GLP-1 drugs. It is a recurring pattern in the files, so it is treated as doubtful rather than impossible. No row has a negative amount, spending without prescriptions, or parts that don't add up to the total.

**Some drug names contain commas**, such as `"IMFINZI, 1"`. DuckDB's automatic CSV detection missed the quoting, so it is set explicitly. Spending files also cut drug names to 10 characters, so drugs are matched by code, never by name.

**The drug product file holds a snapshot for every quarter since Q3 2014**, so each drug code appears many times. Joining to it without picking a quarter would multiply spending.

**The enrollment file lists every month twice**, an early figure (`P`) and an updated one (`U`). The updated one is used when it exists. Puerto Rico is not in the file, so its per-person metric is blank. So is the national total's, because dividing it by a sum without Puerto Rico would be misleading.

**An enrollment of 0 means the state couldn't report.** Rhode Island shows 0 for December 2024, with the footnote "Unable to Provide Data due to System Limitations". It is treated as missing, so the per-person metric is blank for that quarter.

**A state's total usually moves only a few percent a quarter.** Prescriptions for all drugs rose or fell more than 15% in 43 of 468 state-quarters. A big move often reverses the next quarter. The checks hold every number in such a quarter, because the rows can all be there while the amounts inside them are incomplete.

## State websites

Checked 2026-12-28.

- **Ten states have a notice list a script can read:** DE, GA, IL, KY, MD, MS, NC, NV, OK and SC. Only NC, NV and MS had notices that mention GLP-1 drugs. Mississippi's list goes back only to October 2026.
- **Illinois also publishes its Preferred Drug List**, with an archive. The library keeps each version since March 2025. A list says whether each drug is preferred, not preferred or needs approval first. It is dated by when it takes effect, and stays in force until the next one.
- **Arizona, California, Hawaii and Pennsylvania** build their pages with JavaScript, so a script sees no list.
- **Colorado, Louisiana, Maine, Massachusetts, Minnesota and New York** refuse scripts. Minnesota let the script in once, then sent it to a bot check.
- **No federal page covers every state.** Medicaid.gov lists state plan changes but refuses scripts. The FDA drug shortage list and the Federal Register are open to scripts; neither covers state coverage decisions, and neither is used.
- **A notice often has two dates**, when it was published and when the change starts. The library uses the publication date and skips dates that follow the word "effective".

## GLP-1 drugs

**Price per unit is only comparable within one form.** Wegovy and Ozempic now come as injections (mL) and tablets, so each form is a separate drug in the metrics.

**Pens of different strengths have different prices per mL.** Price changes are worked out per drug code, so patients moving to a stronger pen count as volume, not price.

**Single-pen and vial codes often have no national average cost.** They are left out of the price comparison but still count toward spend.

**The use of each drug (diabetes or weight loss) was set by hand** from its main approved use. Generic liraglutide in 5-packs is treated as weight loss and in 2- or 3-packs as diabetes. Some drugs have other approved uses, so this column is a simplification.

## Known oddities to investigate (not for the agent)

- **Illinois, Q2 2026:** prescriptions for all drugs fell 29% (5.47 to 3.87 million). Managed care fell 31%, but prescriptions paid directly by the state and enrollment fell only 2%. Every row type is there and the fall is similar across drugs. Likely missing managed care data; not confirmed.
- **Other states, Q2 2026:** the same kind of all-drug fall in NJ (44%), ME (36%), PA (33%), KS (32%), NV, KY, OH, MN, CA, IA and IN (15 to 18%). Late reporting is one possible cause.
- **Illinois, Trulicity and Ozempic:** Illinois uses about four times the typical state's Trulicity per person and a sixth of its Ozempic injections (Q1 2026). This fits its drug lists: in every version since March 2025, Trulicity is preferred and Ozempic injections are not.
- **Minnesota, Q2 2024:** fee-for-service rows fell to 19% of the state's median. Likely missing data; not confirmed.
- **Delaware, Wegovy, Zepbound, Mounjaro and Saxenda:** price is 0.5 to 17% of the national average cost. Zepbound adds up to $0.4 million over 10 quarters, against about $23 million at the national price. Cause unknown.
- **Hawaii, 2024:** most GLP-1 prices are 30 to 70% of the national average cost, and Wegovy and Zepbound sometimes show prescriptions with $0 of spending. Cause unknown.
- **Puerto Rico, Q1 2026:** Zepbound rows disappear completely after $9.9 million of weight-loss GLP-1 spending the quarter before. Cause unknown.
- **California, Rybelsus:** about 45 tablets per prescription, against about 31 in other states, in most quarters. Steady over time, so it may be a real dispensing pattern even though the simple rule calls it a data error.
- **Oklahoma, Q2 2024:** Trulicity and Ozempic prices rose 26 to 29% and fell back the next quarter. Cause unknown.
- **California, New Hampshire, Pennsylvania and South Carolina, Q1 2026:** spending on weight-loss GLP-1 drugs fell 67 to 95%. This fits the January 2026 coverage changes. The library has no notices from these states, because their sites can't be read by the script or list nothing on it.
- **North Carolina, Wegovy injection, Q4 2025:** spending fell 93%, then recovered to $107.8 million by Q2 2026. This fits state bulletins: weight-loss coverage [ended October 1, 2025](https://medicaid.ncdhhs.gov/blog/2025/09/05/nc-medicaid-change-coverage-glp-1-weight-management-medications) and was [reinstated in December](https://medicaid.ncdhhs.gov/blog/2025/12/19/nc-medicaid-reinstitute-coverage-glp-1s-weight-management).
