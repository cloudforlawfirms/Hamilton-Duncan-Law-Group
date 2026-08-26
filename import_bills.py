"""Build bills from Activities.xlsx: import WIP, generate invoice in UI, PATCH via API."""

import pandas as pd
import re
import import_activities as activities_import
from export_cookies import export_cookies
from api import API
from playwright.sync_api import sync_playwright
import numpy as np
import time
import os
from dotenv import load_dotenv
from maps import (
    users_mapping,
    activity_category_mapping,
    expense_category_mapping,
    matter_map,
    client_map,
)
from notification import send_email
from UnbilledCorrecter import check_and_clean_bill, wait_for_bill_id_from_url

load_dotenv()
USER_DATA_DIR = os.getenv("USER_DATA_DIR")

clio = API()


# ---------------------------------------------------------------------------
# Invoice identification helpers
# ---------------------------------------------------------------------------


def get_draft_invoice_ids(clio, matter_ids, client_id):
    """
    Fetch the set of current draft invoice IDs for this client/matter scope.
    Passes no date filters — we only care about state and scope.
    """
    if len(matter_ids) == 1:
        bills = clio.extract_invoice("draft", None, None, matter_ids[0], None)
    else:
        bills = clio.extract_invoice("draft", None, None, None, client_id)
    return {b["id"] for b in bills}


def wait_for_new_invoice(clio, matter_ids, client_id, ids_before, max_attempts=15):
    """
    Poll every 500ms until the new draft invoice appears in the API.
    """
    for attempt in range(max_attempts):
        time.sleep(0.5)

        ids_after = get_draft_invoice_ids(clio, matter_ids, client_id)
        new_ids = ids_after - ids_before

        if len(new_ids) == 1:
            return new_ids.pop()

        if len(new_ids) > 1:
            raise RuntimeError(
                f"Expected 1 new draft invoice but found {len(new_ids)}: {new_ids}. "
                f"Check for stale or duplicate drafts in Clio before retrying."
            )

        print(
            f"    Poll {attempt + 1}/{max_attempts}: invoice not yet visible, retrying in 0.5s..."
        )

    raise TimeoutError(
        f"New draft invoice never appeared after {max_attempts} attempts "
        f"for matters {matter_ids}."
    )


# ---------------------------------------------------------------------------
# Data loading and cleaning
# ---------------------------------------------------------------------------


def load_activities(file_path, sheet_name):
    """Read and unpivot the Excel sheet so Fees, Disbursements, and Tax
    each become their own activity row if their amount > 0.
    """

    activities_data = pd.read_excel(file_path, sheet_name=sheet_name)
    activities_data = activities_data.replace([np.nan, np.inf, -np.inf, pd.NaT], "")

    # Strip whitespace from column headers
    activities_data.columns = activities_data.columns.astype(str).str.strip()

    unpivoted_rows = []

    # Helper function to find a column name dynamically regardless of position
    def get_col_value(row, possible_names):
        for name in possible_names:
            for col in row.index:
                if col.lower() == name.lower():
                    return row[col]
        return ""

    for idx, row in activities_data.iterrows():
        client_name = str(get_col_value(row, ["Client Name", "Client"])).strip()
        client_id = client_map.get(client_name, "")

        # Clean Matter Number (handles both "MAT8872" and "8872")
        raw_matter = str(
            get_col_value(row, ["Matter Number", "Matter ID", "Matter"])
        ).strip()
        cleaned_matter = re.sub(r"^MAT", "", raw_matter, flags=re.IGNORECASE)
        cleaned_matter = re.sub(r"\.0$", "", cleaned_matter).strip()

        matter_id = matter_map.get(cleaned_matter) or matter_map.get(raw_matter)
        if not matter_id and cleaned_matter.isdigit():
            matter_id = int(cleaned_matter)

        # 3. Invoice Metadata - Pulling from "Invoice Number" (Column B)
        bill_number = str(get_col_value(row, ["Invoice Number", "Bill Number"])).strip()

        # Fallback to Invoice ID if Invoice Number is blank
        if not bill_number or bill_number.lower() in ("nan", "none"):
            bill_number = str(get_col_value(row, ["Invoice ID"])).strip()

        bill_date = get_col_value(row, ["Invoice Date", "Bill Date"])
        due_date = bill_date  # Default due_date to bill_date

        def safe_float(val):
            try:
                val_str = (
                    str(val)
                    .replace("$", "")
                    .replace(",", "")
                    .replace("—", "")
                    .replace("-", "")
                    .strip()
                )
                return (
                    float(val_str) if val_str not in ("", "None", "nan", ".") else 0.0
                )
            except ValueError:
                return 0.0

        fees_amt = safe_float(get_col_value(row, ["Fees"]))
        disbursements_amt = safe_float(
            get_col_value(row, ["Disbursements", "Disbursement"])
        )
        tax_amt = safe_float(get_col_value(row, ["Tax"]))

        # 1. FEES ACTIVITY
        if fees_amt > 0:
            unpivoted_rows.append(
                {
                    "client_name": client_name,
                    "client_id": client_id,
                    "matter_number": cleaned_matter,
                    "matter_id": matter_id,
                    "user": "",
                    "user_id": None,
                    "date": bill_date,
                    "type": "TimeEntry",
                    "activity_description": "Services",
                    "activity_description_id": activity_category_mapping.get(
                        "Services", None
                    ),
                    "expense_category": "",
                    "expense_category_id": None,
                    "note": "Fees",
                    "nonbillable": False,
                    "quantity": 1.0,
                    "price": fees_amt,
                    "discount": 0,
                    "tax": 0,
                    "billed": True,
                    "bill_number": bill_number,
                    "bill_date": bill_date,
                    "due_date": due_date,
                    "interest": 0,
                    "bill_status": "draft",
                }
            )

        # 2. DISBURSEMENTS ACTIVITY
        if disbursements_amt > 0:
            unpivoted_rows.append(
                {
                    "client_name": client_name,
                    "client_id": client_id,
                    "matter_number": cleaned_matter,
                    "matter_id": matter_id,
                    "user": "",
                    "user_id": None,
                    "date": bill_date,
                    "type": "ExpenseEntry",
                    "activity_description": "",
                    "activity_description_id": None,
                    "expense_category": "Expenses",
                    "expense_category_id": expense_category_mapping.get(
                        "Expenses", None
                    ),
                    "note": "Disbursements",
                    "nonbillable": False,
                    "quantity": 1.0,
                    "price": disbursements_amt,
                    "discount": 0,
                    "tax": 0,
                    "billed": True,
                    "bill_number": bill_number,
                    "bill_date": bill_date,
                    "due_date": due_date,
                    "interest": 0,
                    "bill_status": "draft",
                }
            )

        # 3. TAX ACTIVITY
        if tax_amt > 0:
            unpivoted_rows.append(
                {
                    "client_name": client_name,
                    "client_id": client_id,
                    "matter_number": cleaned_matter,
                    "matter_id": matter_id,
                    "user": "",
                    "user_id": None,
                    "date": bill_date,
                    "type": "ExpenseEntry",
                    "activity_description": "",
                    "activity_description_id": None,
                    "expense_category": "Expenses",
                    "expense_category_id": expense_category_mapping.get(
                        "Expenses", None
                    ),
                    "note": "Tax",
                    "nonbillable": False,
                    "quantity": 1.0,
                    "price": tax_amt,
                    "discount": 0,
                    "tax": 0,
                    "billed": True,
                    "bill_number": bill_number,
                    "bill_date": bill_date,
                    "due_date": due_date,
                    "interest": 0,
                    "bill_status": "draft",
                }
            )

    columns = [
        "client_name",
        "client_id",
        "matter_number",
        "matter_id",
        "user",
        "user_id",
        "date",
        "type",
        "activity_description",
        "activity_description_id",
        "expense_category",
        "expense_category_id",
        "note",
        "nonbillable",
        "quantity",
        "price",
        "discount",
        "tax",
        "billed",
        "bill_number",
        "bill_date",
        "due_date",
        "interest",
        "bill_status",
    ]

    data = pd.DataFrame(unpivoted_rows, columns=columns)

    for col in ("date", "bill_date", "due_date"):
        if col in data.columns and not data.empty:
            data[col] = pd.to_datetime(data[col], errors="coerce")
            data[col] = data[col].apply(
                lambda x: x.strftime("%Y-%m-%d") if not pd.isna(x) else ""
            )

    return data


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def import_bills(file_path, sheet_name):

    data = load_activities(file_path, sheet_name)
    print(data.head())

    # Split into rows that have an invoice number and those that don't
    data_invoice = data[data["bill_number"] != ""]
    data_no_invoice = data[
        data["bill_number"] == ""
    ]  # noqa: F841 — reserved for future use

    invoice_groups = [
        (bill, group) for bill, group in data_invoice.groupby("bill_number")
    ]

    print(f"Total activities : {len(data)}")
    print(f"Total invoices   : {len(invoice_groups)}")

    # Load the set of already-uploaded invoice numbers so we can skip them
    uploaded_path = f"Files/uploaded_invoices_{sheet_name}.txt"
    try:
        with open(uploaded_path, "r") as f:
            uploaded_invoices = {line.strip() for line in f}
    except FileNotFoundError:
        uploaded_invoices = set()

    print(f"Already uploaded : {uploaded_invoices}\n")

    time_start = time.time()

    with sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(
            USER_DATA_DIR,
            headless=True,
        )
        page = browser.new_page()

        for bill_number, group_df in invoice_groups:

            if str(bill_number) in uploaded_invoices:
                print(f"Skipping already-uploaded invoice {bill_number}")
                continue

            try:
                # ----------------------------------------------------------
                # Extract and validate core fields up front
                # ----------------------------------------------------------
                client_name = group_df["client_name"].iloc[0]
                client_id = group_df["client_id"].iloc[0]
                matter_ids = group_df["matter_id"].dropna().unique().tolist()
                matter_numbers = (
                    group_df["matter_number"].unique().tolist()
                )  # noqa: F841

                bill_date = group_df["bill_date"].iloc[0]
                due_date = group_df["due_date"].iloc[0]

                if not bill_date or not due_date:
                    raise ValueError(
                        f"bill_date or due_date is missing for bill {bill_number}. "
                        f"Got bill_date={bill_date!r}, due_date={due_date!r}"
                    )

                # Build the activity date range (interest charges use bill_date)
                activity_dates = (
                    group_df["date"].replace("", pd.NA).dropna().unique().tolist()
                )
                interest = group_df["interest"].iloc[0]
                if interest not in ("", 0, None):
                    activity_dates.append(bill_date)

                if not activity_dates:
                    raise ValueError(f"No valid activity dates for bill {bill_number}")

                start_date = min(activity_dates)
                end_date = max(activity_dates)

                print(f"\nProcessing bill {bill_number}")
                print(
                    f"  Range : {start_date} → {end_date}  |  "
                    f"bill={bill_date}  due={due_date}"
                )

                # ----------------------------------------------------------
                # Safety check: no unbilled activities should exist in range
                # ----------------------------------------------------------
                # skip = False
                # for matter_id in matter_ids:
                #     unbilled = clio.get_activities(
                #         "unbilled", matter_id, start_date, end_date
                #     )
                #     if unbilled:
                #         skip = True
                #         msg = f"Matter {matter_id} has unbilled activities in range"
                #         print(f"  SKIP: {msg}")
                #         with open(
                #             f"Files/failed_invoices_{sheet_name}.txt",
                #             "a",
                #             encoding="utf-8",
                #         ) as f:
                #             f.write(f"{bill_number} - {msg}\n")
                #         break

                # if skip:
                #     continue

                # ----------------------------------------------------------
                # STEP 1 — Import WIP activities into Clio
                # ----------------------------------------------------------
                activities_import.import_activities(group_df, bill_number, sheet_name)

                # ----------------------------------------------------------
                # SNAPSHOT — Record all existing draft IDs before generation
                # so we can identify the new one by set difference afterward.
                # ----------------------------------------------------------
                ids_before = get_draft_invoice_ids(clio, matter_ids, client_id)
                print(f"  Draft IDs before generation : {ids_before}")

                # ----------------------------------------------------------
                # STEP 2 — Generate the invoice in the Clio UI
                # ----------------------------------------------------------
                # Extract the primary matter number for this bill group
                primary_matter_number = str(group_df["matter_number"].iloc[0])

                page.keyboard.press("Escape")
                page.goto("https://ca.app.clio.com/nc/#/bills/new_bills")

                filter_btn = page.get_by_role("button", name="Filter", exact=True)
                if filter_btn.get_attribute("aria-expanded") == "false":
                    filter_btn.click()

                page.get_by_role("combobox", name="Activities Date Range select").fill(
                    start_date
                )
                page.get_by_role("combobox", name="select", exact=True).fill(end_date)

                # Scope Search interactions to the main content panel
                search_panel = page.get_by_test_id("layout-main-content")
                search_panel.get_by_role("textbox", name="Search").dblclick()

                # Type the Matter ID directly into the search bar
                search_panel.get_by_role("textbox", name="Search").fill(
                    primary_matter_number
                )
                search_panel.get_by_role("button", name="Search").click()

                page.wait_for_timeout(1000)

                # Select the checkbox on the row matching the Matter ID or Client
                page.get_by_role("row").filter(
                    has_text=primary_matter_number
                ).first.get_by_role("checkbox").click()

                page.get_by_role("button", name="Generate").click(timeout=20000)
                page.wait_for_timeout(500)

                page.get_by_role("combobox", name="Issue date").fill(bill_date)
                page.get_by_role("combobox", name="Due date").fill(due_date)

                page.get_by_text("Generate invoices").first.click()

                # Check if multi-matter option exists before clicking (if single matter)
                combine_checkbox = page.get_by_role(
                    "checkbox", name="Combine multiple matters for"
                )
                if combine_checkbox.is_visible():
                    combine_checkbox.click()

                page.get_by_role("button", name="Generate bills").click()

                # ----------------------------------------------------------
                # STEP 3 — Deterministically identify the newly created invoice
                #
                # The new Clio ID is the only ID that appears in ids_after
                # but was absent from ids_before — unaffected by how many
                # other drafts exist for unrelated bills.
                # ----------------------------------------------------------
                clio_id = wait_for_bill_id_from_url(page)
                if clio_id is None:
                    clio_id = wait_for_new_invoice(
                        clio, matter_ids, client_id, ids_before
                    )
                print(f"  Identified new invoice: Clio ID = {clio_id}")

                # ----------------------------------------------------------
                # STEP 4 — Bill checker: remove non-MIGRATED line items (UI)
                # Blocking — must finish before the next bill is generated.
                # ----------------------------------------------------------
                if not check_and_clean_bill(page, clio_id, bill_number, sheet_name):
                    with open(
                        f"Files/failed_invoices_{sheet_name}.txt",
                        "a",
                        encoding="utf-8",
                    ) as f:
                        f.write(
                            f"{bill_number} - Bill checker failed; see manual_review file\n"
                        )
                    continue

                # ----------------------------------------------------------
                # STEP 5 — Update the invoice with metadata
                # ----------------------------------------------------------
                state = "draft"
                discount = float(
                    pd.to_numeric(group_df["discount"], errors="coerce").fillna(0).sum()
                )

                clio.update_invoice(
                    clio_id, bill_number, bill_date, due_date, state, discount
                )
                print(f"  Updated bill {bill_number} → Clio ID {clio_id}")

                # Record success so reruns skip this invoice
                with open(uploaded_path, "a") as f:
                    f.write(f"{bill_number}\n")

            except Exception as e:
                print(f"Error processing bill {bill_number}: {e}")
                with open(
                    f"Files/failed_invoices_{sheet_name}.txt", "a", encoding="utf-8"
                ) as f:
                    f.write(f"{bill_number} - {e}\n")
                continue

        browser.close()

    send_email(
        subject=f"Upload complete for {sheet_name}",
        body=f"Upload complete for {sheet_name}",
    )

    print(f"\nTime taken: {time.time() - time_start:.1f}s")


# ---------------------------------------------------------------------------


if __name__ == "__main__":
    # export_cookies()
    file_path = "Files/Activities testing On Hamilton Production Account.xlsx"
    sheet_name = "Activities"
    import_bills(file_path, sheet_name)
