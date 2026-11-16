"""Yardi Breeze tenant import file: template shape, field rules, and tenants left out."""

import csv
import io
import re
from datetime import date, datetime
from pathlib import Path

import openpyxl
import pytest

from leasedesk import db, demo_data, portfolio, yardi
from leasedesk.db import LeaseRecord
from leasedesk.models import LeaseAbstract, RentStep

AS_OF = date(2026, 11, 10)
TEMPLATE = Path(__file__).resolve().parents[1] / "Yardi Templates" / "Tenant_Template_Yardi.xlsx"


def record(doc_id, **fields) -> LeaseRecord:
    fields.setdefault("property_name", "Elm Plaza")
    a = LeaseAbstract(**fields)
    return LeaseRecord(id=doc_id, file_name=f"lease{doc_id}.pdf", file_sha256=str(doc_id), stored_path="x",
                       page_count=1, is_scanned=False, status="approved", ai_abstract=a, abstract=a, error=None,
                       input_tokens=None, output_tokens=None, is_demo=False, created_at="", abstracted_at=None,
                       reviewed_at=None)


def lease(doc_id, name, suite="Suite 101", start=date(2024, 1, 1), end=date(2029, 12, 31), rent=3000.0, **extra):
    schedule = [RentStep(start_date=start, end_date=end, monthly_rent=rent)] if rent is not None else []
    return record(doc_id, tenant_name=name, suite=suite, commencement_date=start, expiration_date=end,
                  base_rent_schedule=schedule, **extra)


def demo_groups(conn):
    demo_data.load_demo_into_db(conn, AS_OF)
    return portfolio.tenant_groups(db.list_documents(conn, db.STATUS_APPROVED))


@pytest.mark.skipif(not TEMPLATE.exists(), reason="Yardi template files not found")
def test_columns_match_yardis_template():
    ws = openpyxl.load_workbook(TEMPLATE)[yardi.TEMPLATE_SHEET]
    assert [c.value for c in ws[1]] == yardi.TENANT_COLUMNS


@pytest.mark.parametrize("suite, code", [("Suite 104", "104"), ("Ste. B-2", "B2"), ("#7", "7"), ("Unit a110", "A110"),
                                         ("Pad 1", "PAD1"), (None, ""), ("  ", "")])
def test_unit_code(suite, code):
    assert yardi.unit_code(suite) == code


def test_every_demo_tenant_row_follows_the_template_rules(conn):
    groups = demo_groups(conn)
    rows, skipped = yardi.tenant_rows(groups, AS_OF)
    assert len(rows) + len(skipped) == len(groups) and rows
    by_name = {g.name: g for g in groups}
    for r in rows:
        assert list(r) == yardi.TENANT_COLUMNS
        for col in ["Property_Name", "Unit_Code", "LastName", "LeaseFromDate", "LeaseToDate", "MoveInDate"]:
            assert r[col], (col, r)
        assert re.fullmatch(r"[A-Z0-9]{1,8}", r["Unit_Code"])
        for col in ["LeaseFromDate", "LeaseToDate", "MoveInDate"]:
            datetime.strptime(r[col], "%m/%d/%Y")
        assert re.fullmatch(r"\d+\.\d\d", r["Rent"])
        assert r["Status"] in {"Current", "Future"}
        assert r["FirstName"] == r["MiddleName"] == ""
        assert r["IsRetail"] == "1" and r["IsMTM"] == "0"
        assert len(r["Notes"]) <= yardi.MAX_NOTES and len(r["LastName"]) <= yardi.MAX_LAST_NAME
        t = by_name[r["LastName"]].terms
        assert float(r["Rent"]) == pytest.approx(t.current_monthly_rent(AS_OF))
        assert r["LeaseToDate"] == f"{t.expiration_date:%m/%d/%Y}"


def test_tenants_that_cant_be_written_are_left_out_with_a_reason():
    records = [
        lease(1, "Good Tenant LLC"),
        lease(2, "No Suite LLC", suite=None),
        lease(3, "Long Unit LLC", suite="Suite ABCDEFGHI"),
        lease(4, "No Start LLC", start=None),
        lease(5, "No End LLC", end=None),
        lease(6, "Gone LLC", start=date(2015, 1, 1), end=date(2020, 12, 31)),
        lease(7, "Free Rent LLC", rent=None),
    ]
    rows, skipped = yardi.tenant_rows(portfolio.tenant_groups(records), AS_OF)
    assert [r["LastName"] for r in rows] == ["Good Tenant LLC"]
    assert {s.tenant: s.reason for s in skipped} == {
        "No Suite LLC": yardi.SKIP_NO_UNIT, "Long Unit LLC": yardi.SKIP_UNIT_TOO_LONG,
        "No Start LLC": yardi.SKIP_NO_START, "No End LLC": yardi.SKIP_NO_END,
        "Gone LLC": yardi.SKIP_EXPIRED, "Free Rent LLC": yardi.SKIP_NO_RENT}


def test_future_tenant_gets_the_rent_that_applies_when_rent_begins():
    start = date(2027, 3, 1)
    a = lease(1, "Soon LLC", start=start, end=date(2032, 2, 28), rent=None,
              rent_commencement_date=date(2027, 6, 1))
    a.abstract.base_rent_schedule = [RentStep(start_date=date(2027, 6, 1), end_date=date(2032, 2, 28),
                                              monthly_rent=4100.0)]
    rows, skipped = yardi.tenant_rows(portfolio.tenant_groups([a]), AS_OF)
    assert not skipped
    assert rows[0]["Status"] == "Future" and rows[0]["Rent"] == "4100.00"
    assert rows[0]["LeaseFromDate"] == rows[0]["MoveInDate"] == "03/01/2027"


def test_amendment_extension_sets_the_lease_to_date():
    base = lease(1, "Acme Shoes LLC", end=date(2026, 12, 31))
    ext = record(2, document_type="amendment", tenant_name="Acme Shoes LLC", lease_date=date(2026, 6, 1),
                 expiration_date=date(2031, 12, 31))
    rows, _ = yardi.tenant_rows(portfolio.tenant_groups([base, ext]), AS_OF)
    assert rows[0]["LeaseFromDate"] == "01/01/2024" and rows[0]["LeaseToDate"] == "12/31/2031"


def test_not_retail_sets_isretail_to_zero():
    rows, _ = yardi.tenant_rows(portfolio.tenant_groups([lease(1, "Billboard Co")]), AS_OF, retail=False)
    assert rows[0]["IsRetail"] == "0"


def test_xlsx_has_the_template_sheet_and_text_values(conn):
    rows, _ = yardi.tenant_rows(demo_groups(conn), AS_OF)
    ws = openpyxl.load_workbook(io.BytesIO(yardi.to_xlsx(rows))).active
    assert ws.title == yardi.TEMPLATE_SHEET
    assert [c.value for c in ws[1]] == yardi.TENANT_COLUMNS
    assert ws.max_row == len(rows) + 1
    first = [c.value for c in ws[2]]
    assert first[0] == rows[0]["Property_Name"] and first[5] == rows[0]["Rent"]
    assert all(isinstance(v, str) for v in first if v is not None)


def test_csv_round_trips(conn):
    rows, _ = yardi.tenant_rows(demo_groups(conn), AS_OF)
    back = list(csv.DictReader(io.StringIO(yardi.to_csv(rows).decode("utf-8"))))
    assert back == rows
