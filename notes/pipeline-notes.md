# Pipeline notes

What we learned about the data while building the pipeline. The general notes are also a source for the audit agent, so each one says what was seen, when, and what it means. The agent must not see the last section, because it hints at the answers.

## CMS files

**CMS replaces files without renaming them** (seen 2026-12-27). The 2024 and 2025 spending files are named `updated11242026` and the catalog says they changed on November 24, but the server shows they were replaced on December 7. A version is therefore identified by its contents (SHA-256), not its name or catalog date.

**State code `XX` is the national total, not a state** (seen 2026-12-27). Adding it to the states would roughly double spending. It comes to 7 to 9% more than the sum of the states, which fits states hiding more small counts than the national rows do. If that gap widens in one quarter, state rows may be missing.

**About half of all rows are hidden** (6.66 of 13.25 million). Every hidden row has blank units, prescriptions and spend. Blank means unknown, not zero.

**Some drug names contain commas**, such as `"IMFINZI, 1"`. DuckDB's automatic CSV detection missed the quoting, so it is set explicitly. Spending files also cut drug names to 10 characters, so drugs are matched by code, never by name.

**The drug product file holds a snapshot for every quarter since Q3 2014**, so each drug code appears many times. Joining to it without picking a quarter would multiply spending.

**The enrollment file lists every month twice**, an early figure (`P`) and an updated one (`U`). The updated one is used when it exists. Puerto Rico is not in the file, so its per-person metric is blank. So is the national total's, because dividing it by a sum without Puerto Rico would be misleading.

## State websites

Checked 2026-12-28.

- **Ten states have a notice list a script can read:** DE, GA, IL, KY, MD, MS, NC, NV, OK and SC. Only NC, NV and MS had notices that mention GLP-1 drugs. Mississippi's list goes back only to October 2026.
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

- **Minnesota, Q2 2024:** fee-for-service rows fell to 19% of the state's median. Likely missing data; not confirmed.
- **Delaware, Wegovy, every quarter:** price is 2 to 7% of the national average cost. Cause unknown.
- **Puerto Rico, Q1 2026:** Zepbound rows disappear completely after $9.9 million of weight-loss GLP-1 spending the quarter before. Cause unknown.
- **California, Rybelsus:** about 45 tablets per prescription, against about 31 in other states, in most quarters. Steady over time, so it may be a real dispensing pattern even though the simple rule calls it a data error.
- **Oklahoma, Q2 2024:** Trulicity and Ozempic prices rose 26 to 29% and fell back the next quarter. Cause unknown.
- **California, New Hampshire, Pennsylvania and South Carolina, Q1 2026:** spending on weight-loss GLP-1 drugs fell 67 to 95%. This fits the January 2026 coverage changes; the state notices still need to be collected.
- **North Carolina, Wegovy injection, Q4 2025:** spending fell 93%, then recovered to $107.8 million by Q2 2026. This fits state bulletins: weight-loss coverage [ended October 1, 2025](https://medicaid.ncdhhs.gov/blog/2025/09/05/nc-medicaid-change-coverage-glp-1-weight-management-medications) and was [reinstated in December](https://medicaid.ncdhhs.gov/blog/2025/12/19/nc-medicaid-reinstitute-coverage-glp-1s-weight-management).
