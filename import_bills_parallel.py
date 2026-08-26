"""Build bills from Hamilton Excel format: import WIP, generate invoice in UI, PATCH via API.

Outputs a JSON manifest for a secondary parallel cleanup script.
Includes pre-cleanup of stale unbilled WIP and automatic rollback if generation fails.
"""

import json
import os
import re
import time
from dotenv import load_dotenv
import numpy as np
import pandas as pd
from playwright.sync_api import sync_playwright

from api import API
from export_cookies import export_cookies
import import_activities as activities_import
from maps import (
    activity_category_mapping,
    client_map,
    expense_category_mapping,
    matter_map,
    users_mapping,
)
from notification import send_email
from UnbilledCorrecter import wait_for_bill_id_from_url

load_dotenv()
USER_DATA_DIR = os.getenv("USER_DATA_DIR")

clio = API()


# ---------------------------------------------------------------------------
# Invoice identification helpers
# ---------------------------------------------------------------------------


def get_draft_invoice_ids(clio, matter_ids, client_id):
    """Fetch the set of current draft invoice IDs for this client/matter scope."""
    if len(matter_ids) == 1:
        bills = clio.extract_invoice("draft", None, None, matter_ids[0], None)
    else:
        bills = clio.extract_invoice("draft", None, None, None, client_id)
    return {b["id"] for b in bills}


def wait_for_new_invoice(clio, matter_ids, client_id, ids_before, max_attempts=15):
    """Poll every 500ms until the new draft invoice appears in the API."""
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
    """Read the Hamilton Excel sheet directly into a normalized DataFrame."""
    activities_data = pd.read_excel(file_path, sheet_name=sheet_name)
    activities_data = activities_data.replace([np.nan, np.inf, -np.inf, pd.NaT], "")

    # Strip whitespace from column headers
    activities_data.columns = activities_data.columns.astype(str).str.strip()

    rows = []

    for idx, row in activities_data.iterrows():
        # Matter parsing
        raw_matter = str(row.get("Matter number", "")).strip()
        cleaned_matter = re.sub(r"^MAT", "", raw_matter, flags=re.IGNORECASE)
        cleaned_matter = re.sub(r"\.0$", "", cleaned_matter).strip()

        matter_id = matter_map.get(cleaned_matter) or matter_map.get(raw_matter)
        if not matter_id and cleaned_matter.isdigit():
            matter_id = int(cleaned_matter)

        # Client parsing
        client_name = str(row.get("Client name", "")).strip() or str(row.get("Client", "")).strip()
        client_id = client_map.get(client_name, None)

        # Invoice metadata
        bill_number = str(row.get("Bill number", "")).strip()
        bill_number = re.sub(r"\.0$", "", bill_number)

        # Date parsing (Handles Excel integer serials like 42395 & YYYY-MM-DD strings)
        raw_bill_date = row.get("Bill Date", "")
        if str(raw_bill_date).strip().isdigit():
            parsed_date = pd.to_datetime(float(raw_bill_date), unit="D", origin="1899-12-30", errors="coerce")
        else:
            parsed_date = pd.to_datetime(raw_bill_date, errors="coerce")

        bill_date = parsed_date.strftime("%Y-%m-%d") if pd.notna(parsed_date) else ""
        due_date = bill_date

        # User mapping
        lawyer = str(row.get("WorkingLawyer", "")).strip()
        user_id = users_mapping.get(lawyer, None) if lawyer else None

        # Activity details
        entry_type = str(row.get("Type", "TimeEntry")).strip()
        desc_type = str(row.get("Description", "")).strip()
        note = f"{desc_type}"

        # Quantities & Pricing
        try:
            quantity = float(row.get("Hours", 1.0))
        except (ValueError, TypeError):
            quantity = 1.0

        try:
            rate_val = float(row.get("Rate", 0.0))
            amt_val = float(row.get("Amount", 0.0))
            # Handle negative credit lines where Amount is negative
            price = -abs(rate_val) if amt_val < 0 else rate_val
        except (ValueError, TypeError):
            price = 0.0

        nonbillable = str(row.get("Non-billable", "")).upper() == "TRUE"

        # Categories
        activity_desc_id = None
        expense_cat_id = None

        if entry_type == "TimeEntry":
            activity_desc_id = activity_category_mapping.get("Services", None)
        else:
            expense_cat_id = expense_category_mapping.get("Expenses", None)

        rows.append(
            {
                "client_name": client_name,
                "client_id": client_id,
                "matter_number": cleaned_matter,
                "matter_id": matter_id,
                "user": lawyer,
                "user_id": user_id,
                "date": bill_date,
                "type": entry_type,
                "activity_description": "Services" if entry_type == "TimeEntry" else "",
                "activity_description_id": activity_desc_id,
                "expense_category": "Expenses" if entry_type == "ExpenseEntry" else "",
                "expense_category_id": expense_cat_id,
                "note": note,
                "nonbillable": nonbillable,
                "quantity": quantity,
                "price": price,  # Hourly rate passed to Clio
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
        "client_name", "client_id", "matter_number", "matter_id", "user", "user_id",
        "date", "type", "activity_description", "activity_description_id",
        "expense_category", "expense_category_id", "note", "nonbillable",
        "quantity", "price", "discount", "tax", "billed", "bill_number",
        "bill_date", "due_date", "interest", "bill_status"
    ]

    data = pd.DataFrame(rows, columns=columns)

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

    data_invoice = data[data["bill_number"] != ""]

    # Preserve original Excel sheet row order
    unique_bills = data_invoice["bill_number"].unique()
    invoice_groups = [
        (bill, data_invoice[data_invoice["bill_number"] == bill])
        for bill in unique_bills
    ]

    print(f"Total activities : {len(data)}")
    print(f"Total invoices   : {len(invoice_groups)}")

    skip_invoices = set()

    # 1. Load already-cleaned/uploaded invoices
    uploaded_path = f"Files/uploaded_invoices_{sheet_name}.txt"
    if os.path.exists(uploaded_path):
        with open(uploaded_path, "r", encoding="utf-8") as f:
            skip_invoices.update(line.strip() for line in f if line.strip())

    # 2. Load already-generated manifest invoices
    manifest_path = f"Files/manifest_{sheet_name}.json"
    if os.path.exists(manifest_path):
        with open(manifest_path, "r", encoding="utf-8") as f:
            try:
                manifest_data = json.load(f)
                skip_invoices.update(
                    str(item["bill_number"])
                    for item in manifest_data
                    if "bill_number" in item
                )
            except json.JSONDecodeError:
                pass

    print(f"Skipping {len(skip_invoices)} previously generated/uploaded invoices.\n")

    time_start = time.time()

    with sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(
            USER_DATA_DIR,
            headless=False,
        )
        page = browser.new_page()

        for bill_number, group_df in invoice_groups:
            if str(bill_number) in skip_invoices:
                print(f"Skipping already-processed invoice {bill_number}")
                continue

            created_activity_ids = []

            try:
                client_id = group_df["client_id"].iloc[0]
                matter_ids = group_df["matter_id"].dropna().unique().tolist()
                bill_date = group_df["bill_date"].iloc[0]
                due_date = group_df["due_date"].iloc[0]

                if not bill_date or not due_date:
                    raise ValueError(
                        f"bill_date or due_date is missing for bill {bill_number}. "
                        f"Got bill_date={bill_date!r}, due_date={due_date!r}"
                    )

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

                # --- STEP 0 — PRE-CLEANUP STALE WIP (PREVENTS TRIPLING) ---
                # Delete any unbilled activities currently lingering on this matter before importing fresh WIP
                for m_id in matter_ids:
                    try:
                        stale_activities = clio.get_activities("unbilled", m_id, start_date, end_date)
                        if stale_activities:
                            stale_ids = [act["id"] for act in stale_activities]
                            print(f"  🧹 Cleaning up {len(stale_ids)} stale unbilled activity entries for matter {m_id}...")
                            activities_import.delete_imported_activities(stale_ids)
                    except Exception as clean_err:
                        print(f"  ⚠️ Warning: Could not pre-clean stale WIP: {clean_err}")

                # STEP 1 — Import WIP activities into Clio and record created IDs
                created_activity_ids, _, _ = activities_import.import_activities(
                    group_df, bill_number, sheet_name
                )

                # SNAPSHOT — Record existing draft IDs
                ids_before = get_draft_invoice_ids(clio, matter_ids, client_id)
                print(f"  Draft IDs before generation : {ids_before}")

                # STEP 2 — Generate invoice in UI
                primary_matter_number = str(group_df["matter_number"].iloc[0])

                # Reset page view to main bill generator on every loop iteration
                page.goto("https://ca.app.clio.com/nc/#/bills/new_bills", wait_until="domcontentloaded")
                page.keyboard.press("Escape")

                filter_btn = page.get_by_role("button", name="Filter", exact=True)
                filter_btn.wait_for(state="visible", timeout=10000)

                if filter_btn.get_attribute("aria-expanded") == "false":
                    filter_btn.click()

                # Fill date range
                start_input = page.get_by_role("combobox", name="Activities Date Range select")
                start_input.fill(start_date)
                start_input.blur()

                end_input = page.get_by_role("combobox", name="select", exact=True)
                end_input.fill(end_date)
                end_input.blur()

                # Search matter
                search_panel = page.get_by_test_id("layout-main-content")
                search_box = search_panel.get_by_role("textbox", name="Search")
                search_box.dblclick()
                search_box.fill(primary_matter_number)
                search_panel.get_by_role("button", name="Search").click()

                # Select row
                row_checkbox = page.get_by_role("row").filter(
                    has_text=primary_matter_number
                ).first.get_by_role("checkbox")

                row_checkbox.wait_for(state="visible", timeout=15000)
                row_checkbox.click()

                # Generate invoice modal workflow
                page.get_by_role("button", name="Generate").click(timeout=20000)
                page.wait_for_timeout(500)

                page.get_by_role("combobox", name="Issue date").fill(bill_date)
                page.get_by_role("combobox", name="Due date").fill(due_date)

                page.get_by_text("Generate invoices").first.click()

                combine_checkbox = page.get_by_role(
                    "checkbox", name="Combine multiple matters for"
                )
                if combine_checkbox.is_visible():
                    combine_checkbox.click()

                page.get_by_role("button", name="Generate bills").click()

                # STEP 3 — Identify newly created invoice ID
                clio_id = wait_for_bill_id_from_url(page)
                if clio_id is None:
                    clio_id = wait_for_new_invoice(
                        clio, matter_ids, client_id, ids_before
                    )
                print(f"  Identified new invoice: Clio ID = {clio_id}")

                # STEP 4 — Update metadata via API
                state = "awaiting_payment"
                discount = float(
                    pd.to_numeric(group_df["discount"], errors="coerce").fillna(0).sum()
                )

                clio.update_invoice(
                    clio_id, str(bill_number), bill_date, due_date, state, discount
                )
                print(f"  Updated bill {bill_number} → Clio ID {clio_id}")

                # ----------------------------------------------------------
                # STEP 5 — Write to Manifest Immediately (In-Loop Save)
                # ----------------------------------------------------------
                current_manifest = []
                if os.path.exists(manifest_path):
                    with open(manifest_path, "r", encoding="utf-8") as f:
                        try:
                            current_manifest = json.load(f)
                        except json.JSONDecodeError:
                            current_manifest = []

                current_manifest.append(
                    {
                        "bill_number": str(bill_number),
                        "clio_id": clio_id,
                        "sheet_name": sheet_name,
                    }
                )

                with open(manifest_path, "w", encoding="utf-8") as f:
                    json.dump(current_manifest, f, indent=2)

                print(f"  Saved {bill_number} directly to {manifest_path}")

            except Exception as e:
                print(f"Error processing bill {bill_number}: {e}")

                # --- AUTOMATIC ROLLBACK ---
                # Delete any imported WIP entries for this bill so they don't linger in Clio
                if created_activity_ids:
                    activities_import.delete_imported_activities(created_activity_ids)

                with open(
                    f"Files/failed_invoices_{sheet_name}.txt", "a", encoding="utf-8"
                ) as f:
                    f.write(f"{bill_number} - {e}\n")
                continue

        browser.close()

    total_saved = 0
    if os.path.exists(manifest_path):
        with open(manifest_path, "r", encoding="utf-8") as f:
            total_saved = len(json.load(f))

    print(
        f"\nGeneration completed. Total generated bills logged in {manifest_path}: {total_saved}"
    )

    send_email(
        subject=f"Generation complete for {sheet_name}",
        body=f"Generation complete for {sheet_name}. Total generated bills: {total_saved}.",
    )

    print(f"\nTime taken: {time.time() - time_start:.1f}s")


# ---------------------------------------------------------------------------


if __name__ == "__main__":
    # export_cookies()

    file_path = "Files/7 failed invoices to recreate.xlsx"
    sheet_name = "failed"
    import_bills(file_path, sheet_name)