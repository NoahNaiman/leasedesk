"""A Yardi Breeze tenant import file built from approved, merged lease terms.

Follows Yardi's Breeze "Tenant" import template (sheet "TemplateFile"): one row per occupied unit,
dates as mm/dd/yyyy, rent with two decimals and no dollar sign. The property and the unit must
already exist in Breeze, and their names must match exactly; LeaseDesk can't check that, so the
page says so.

A tenant that can't be written correctly is left out of the file and listed with the reason,
rather than imported with a wrong or missing value. Expired tenants are left out too: Breeze only
takes Current, Future, Notice and Eviction tenants, and LeaseDesk can't tell which of the last two
applies.

Contact details (phone, email) aren't in leases, so those columns are left blank.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date

import pandas as pd

from leasedesk.portfolio import NO_PROPERTY, TenantGroup

# Column order and names exactly as in the template's TemplateFile sheet.
TENANT_COLUMNS = ["Property_Name", "Unit_Code", "LastName", "LeaseFromDate", "LeaseToDate", "Rent", "FirstName",
                  "MiddleName", "PhoneNumber1", "PhoneNumber2", "PhoneNumber3", "PhoneNumber4", "Email", "Status",
                  "MoveInDate", "MoveOutDate", "IsRetail", "IsMTM", "Notes"]
TEMPLATE_SHEET = "TemplateFile"

# Field limits from the template's Tips sheet.
MAX_PROPERTY = 256
MAX_UNIT = 8
MAX_LAST_NAME = 100
MAX_NOTES = 256

STATUS_CURRENT = "Current"
STATUS_FUTURE = "Future"

SKIP_NO_UNIT = "No suite or unit in the lease"
SKIP_UNIT_TOO_LONG = "Unit code is longer than 8 characters"
SKIP_NO_START = "No commencement date"
SKIP_NO_END = "No expiration date"
SKIP_EXPIRED = "Expired per documents"
SKIP_NO_PROPERTY = "No property"
SKIP_NO_RENT = "No base rent in effect (for example, a free-rent period)"


@dataclass(frozen=True)
class Skipped:
    property: str
    tenant: str
    suite: str | None
    reason: str


def unit_code(suite: str | None) -> str:
    """"Suite 104" -> "104", "Ste. B-2" -> "B2". Breeze unit codes allow no special characters."""
    text = re.sub(r"^\s*(suite|ste\.?|unit|space|bldg\.?|#)\s*", "", suite or "", flags=re.IGNORECASE)
    return re.sub(r"[^A-Za-z0-9]", "", text).upper()


def _day(d: date) -> str:
    return f"{d:%m/%d/%Y}"


def _notes(g: TenantGroup) -> str:
    t = g.terms
    parts = []
    if t.tenant_name and t.tenant_name != g.name:
        parts.append(f"Legal name: {t.tenant_name}")
    if t.square_feet:
        parts.append(f"{t.square_feet:,.0f} SF")
    parts.append("from LeaseDesk")
    text = "; ".join(parts)
    return text if len(text) <= MAX_NOTES else text[:MAX_NOTES - 1] + "…"


def tenant_rows(groups: list[TenantGroup], as_of: date, retail: bool = True) -> tuple[list[dict], list[Skipped]]:
    """Rows for the Breeze tenant import, and the tenants left out with the reason."""
    rows, skipped = [], []
    for g in groups:
        t = g.terms
        code = unit_code(t.suite)
        start, end = t.commencement_date, t.expiration_date
        reason = None
        if not g.property or g.property == NO_PROPERTY:
            reason = SKIP_NO_PROPERTY
        elif not code:
            reason = SKIP_NO_UNIT
        elif len(code) > MAX_UNIT:
            reason = SKIP_UNIT_TOO_LONG
        elif start is None:
            reason = SKIP_NO_START
        elif end is None:
            reason = SKIP_NO_END
        elif end < as_of:
            reason = SKIP_EXPIRED
        # Breeze fills a blank rent with the unit's market rent, so a tenant with no rent is left out.
        # A future tenant gets the rent that applies when rent begins.
        rent = None
        if reason is None:
            rent_day = as_of if start <= as_of else max(start, t.rent_commencement_date or start)
            rent = t.current_monthly_rent(rent_day)
            if rent is None:
                reason = SKIP_NO_RENT
        if reason:
            skipped.append(Skipped(g.property, g.name, t.suite, reason))
            continue
        rows.append({
            "Property_Name": g.property[:MAX_PROPERTY],
            "Unit_Code": code,
            "LastName": g.name[:MAX_LAST_NAME],
            "LeaseFromDate": _day(start),
            "LeaseToDate": _day(end),
            "Rent": f"{rent:.2f}",
            "FirstName": "",       # the template says to leave names blank for commercial tenants
            "MiddleName": "",
            "PhoneNumber1": "", "PhoneNumber2": "", "PhoneNumber3": "", "PhoneNumber4": "",
            "Email": "",
            "Status": STATUS_FUTURE if start > as_of else STATUS_CURRENT,
            "MoveInDate": _day(start),
            "MoveOutDate": "",
            "IsRetail": "1" if retail else "0",
            "IsMTM": "0",
            "Notes": _notes(g),
        })
    return rows, skipped


def tenant_frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=TENANT_COLUMNS)


def skipped_frame(skipped: list[Skipped]) -> pd.DataFrame:
    return pd.DataFrame([{"Property": s.property, "Tenant": s.tenant, "Suite": s.suite, "Reason": s.reason}
                         for s in skipped], columns=["Property", "Tenant", "Suite", "Reason"])


def to_csv(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=TENANT_COLUMNS, lineterminator="\r\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def to_xlsx(rows: list[dict]) -> bytes:
    """The template's own shape: one sheet named TemplateFile, every value written as text."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        tenant_frame(rows).astype(str).to_excel(xw, sheet_name=TEMPLATE_SHEET, index=False)
        ws = xw.sheets[TEMPLATE_SHEET]
        for col in ws.iter_cols():
            for cell in col:
                cell.number_format = "@"
    return buf.getvalue()
