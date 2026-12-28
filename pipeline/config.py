"""Where things live, and which CMS datasets the pipeline reads."""
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOCUS_STATE = "IL"  # the state the agents review; the others are the comparison
CATALOG_URL = "https://data.medicaid.gov/api/1/metastore/schemas/dataset/items/{id}"


@dataclass(frozen=True)
class Dataset:
    name: str
    kind: str  # which raw table it loads into
    catalog_id: str


DATASETS = [
    Dataset("sdud_2024", "sdud", "61729e5a-7aa8-448c-8903-ba3e0cd0ea3c"),
    Dataset("sdud_2025", "sdud", "158a1baa-5506-400a-8ec3-97756f0b0536"),
    Dataset("sdud_2026", "sdud", "2957a7f9-9a15-453e-9afd-3bbdcbac8fd3"),
    Dataset("nadac_2024", "nadac", "99315a95-37ac-4eee-946a-3c523b4c481e"),
    Dataset("nadac_2025", "nadac", "f38d0706-1239-442c-a3cc-40ef1b686ac0"),
    Dataset("nadac_2026", "nadac", "fbb83258-11c7-47f5-8b18-5f8e79f7e704"),
    Dataset("drug_products", "drug_products", "0ad65fe5-3ad3-5d79-a3f9-7893ded7963a"),
    Dataset("enrollment", "enrollment", "6165f45b-ca93-5bb5-9d06-db29c692a360"),
]

# Expected header of each kind of file, in order.
COLUMNS = {
    "sdud": [
        "Utilization Type", "State", "NDC", "Labeler Code", "Product Code",
        "Package Size", "Year", "Quarter", "Suppression Used", "Product Name",
        "Units Reimbursed", "Number of Prescriptions", "Total Amount Reimbursed",
        "Medicaid Amount Reimbursed", "Non Medicaid Amount Reimbursed",
    ],
    "nadac": [
        "NDC Description", "NDC", "NADAC Per Unit", "Effective Date",
        "Pricing Unit", "Pharmacy Type Indicator", "OTC", "Explanation Code",
        "Classification for Rate Setting", "Corresponding Generic Drug NADAC Per Unit",
        "Corresponding Generic Drug Effective Date", "As of Date",
    ],
    "drug_products": [
        "Year", "Quarter", "Labeler Name", "NDC", "Labeler Code", "Product Code",
        "Package Size Code", "Drug Category", "Drug Type Indicator",
        "Termination Date", "Unit Type", "Units Per Pkg Size", "FDA Approval Date",
        "Market Date", "FDA Therapeutic Equivalence Code", "FDA Product Name",
        "Clotting Factor Indicator", "Pediatric Indicator", "Package Size Intro Date",
        "Purchased Product Date", "COD Status", "FDA Application Number",
        "Reactivation Date", "Line Extension Drug Indicator",
    ],
    # Every measure in the enrollment file is followed by its own footnotes column.
    "enrollment": [
        "State Abbreviation",
        "State Name",
        "Reporting Period",
        "State Expanded Medicaid",
        "Preliminary or Updated",
        "Final Report",
    ] + [name + suffix for name in [
        "New Applications Submitted to Medicaid and CHIP Agencies",
        "Applications for Financial Assistance Submitted to the State Based Marketplace",
        "Total Applications for Financial Assistance Submitted at State Level",
        "Individuals Determined Eligible for Medicaid at Application",
        "Individuals Determined Eligible for CHIP at Application",
        "Total Medicaid and CHIP Determinations",
        "Medicaid and CHIP Child Enrollment",
        "Total Medicaid and CHIP Enrollment",
        "Total Medicaid Enrollment",
        "Total CHIP Enrollment",
        "Total Adult Medicaid Enrollment",
        "Total Medicaid and CHIP Determinations Processed in Less than 24 Hours",
        "Total Medicaid and CHIP Determinations Processed Between 24 Hours and 7 Days",
        "Total Medicaid and CHIP Determinations Processed Between 8 Days and 30 Days",
        "Total Medicaid and CHIP Determinations Processed between 31 days and 45 days",
        "Total Medicaid and CHIP Determinations Processed in More than 45 Days",
        "Total Call Center Volume (Number of Calls)",
        "Average Call Center Wait Time (Minutes)",
        "Average Call Center Abandonment Rate",
    ] for suffix in ("", " - footnotes")],
}


def snake(column: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", column.lower()).strip("_")
