"""import_open_ar.py: Import Open AR balances as single WIP entries, generate draft bills,
and write manifest incrementally after each bill is generated.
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
import import_activities as activities_import
from maps import (
    activity_category_mapping,
    client_map,
    expense_category_mapping,
    matter_map,
)
from UnbilledCorrecter import wait_for_bill_id_from_url

load_dotenv()
USER_DATA_DIR = os.getenv("USER_DATA_DIR")

clio = API()


def get_draft_invoice_ids(clio, matter_ids, client_id):
    if len(matter_ids) == 1:
        bills = clio.extract_invoice("draft", None, None, matter_ids[0], None)
    else:
        bills = clio.extract_invoice("draft", None, None, None, client_id)
    return {b["id"] for b in bills}


def wait_for_new_invoice(clio, matter_ids, client_id, ids_before, max_attempts=15):
    for attempt in range(max_attempts):
        time.sleep(0.5)
        ids_after = get_draft_invoice_ids(clio, matter_ids, client_id)
        new_ids = ids_after - ids_before
        if len(new_ids) == 1:
            return new_ids.pop()
        if len(new_ids) > 1:
            raise RuntimeError(
                f"Expected 1 new draft invoice but found {len(new_ids)}: {new_ids}"
            )
        print(f"    Poll {attempt + 1}/{max_attempts}: invoice not yet visible...")
    raise TimeoutError(
        f"New draft invoice never appeared after {max_attempts} attempts."
    )


def load_open_ar_activities(file_path, sheet_name):
    """Read Open AR Excel sheet and convert each row into a single activity entry."""
    data_raw = pd.read_excel(file_path, sheet_name=sheet_name)
    data_raw = data_raw.replace([np.nan, np.inf, -np.inf, pd.NaT], "")
    data_raw.columns = data_raw.columns.astype(str).str.strip()

    def get_col_value(row, possible_names):
        for name in possible_names:
            for col in row.index:
                if col.lower() == name.lower():
                    return row[col]
        return ""

    rows = []
    for idx, row in data_raw.iterrows():
        client_name = str(get_col_value(row, ["Client Name", "Client"])).strip()
        client_id = client_map.get(client_name, "")

        raw_matter = str(
            get_col_value(row, ["Matter Number", "Matter ID", "Matter"])
        ).strip()
        cleaned_matter = re.sub(r"^MAT", "", raw_matter, flags=re.IGNORECASE)
        cleaned_matter = re.sub(r"\.0$", "", cleaned_matter).strip()

        matter_id = matter_map.get(cleaned_matter) or matter_map.get(raw_matter)
        if not matter_id and cleaned_matter.isdigit():
            matter_id = int(cleaned_matter)

        bill_number = str(get_col_value(row, ["Invoice Number", "Bill Number"])).strip()
        bill_date = get_col_value(row, ["Invoice Date", "Bill Date"])
        due_date = bill_date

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

        ar_balance = safe_float(
            get_col_value(row, ["Opening AR Balance", "AR Balance", "Balance"])
        )

        if ar_balance > 0:
            rows.append(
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
                    "note": "Opening AR Balance",
                    "nonbillable": False,
                    "quantity": 1.0,
                    "price": ar_balance,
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

    df = pd.DataFrame(rows, columns=columns)
    for col in ("date", "bill_date", "due_date"):
        if col in df.columns and not df.empty:
            df[col] = pd.to_datetime(df[col], errors="coerce").apply(
                lambda x: x.strftime("%Y-%m-%d") if not pd.isna(x) else ""
            )

    return df


def import_open_ar(file_path, sheet_name):
    data = load_open_ar_activities(file_path, sheet_name)
    data_invoice = data[data["bill_number"] != ""]

    # Preserve exact order of appearance from the Excel sheet
    unique_bills = data_invoice["bill_number"].unique()
    invoice_groups = [
        (bill, data_invoice[data_invoice["bill_number"] == bill])
        for bill in unique_bills
    ]

    print(f"Total Open AR Entries : {len(data)}")
    print(f"Total Invoices to Generate: {len(invoice_groups)}")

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
        browser = p.chromium.launch_persistent_context(USER_DATA_DIR, headless=False)
        page = browser.new_page()

        for bill_number, group_df in invoice_groups:
            if str(bill_number) in skip_invoices:
                print(f"Skipping already-processed invoice {bill_number}")
                continue

            try:
                client_id = group_df["client_id"].iloc[0]
                matter_ids = group_df["matter_id"].dropna().unique().tolist()
                bill_date = group_df["bill_date"].iloc[0]
                due_date = group_df["due_date"].iloc[0]

                start_date = bill_date
                end_date = bill_date

                print(
                    f"\nProcessing Open AR bill {bill_number} (Amount: ${group_df['price'].iloc[0]:,.2f})"
                )

                # 1. Import single activity via API
                activities_import.import_activities(group_df, bill_number, sheet_name)

                # 2. Snapshot draft IDs before generation
                ids_before = get_draft_invoice_ids(clio, matter_ids, client_id)

                # 3. Generate invoice in UI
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

                search_panel = page.get_by_test_id("layout-main-content")
                search_panel.get_by_role("textbox", name="Search").dblclick()
                search_panel.get_by_role("textbox", name="Search").fill(
                    primary_matter_number
                )
                search_panel.get_by_role("button", name="Search").click()

                page.wait_for_timeout(1000)

                page.get_by_role("row").filter(
                    has_text=primary_matter_number
                ).first.get_by_role("checkbox").click()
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

                # 4. Identify Clio ID
                clio_id = wait_for_bill_id_from_url(page)
                if clio_id is None:
                    clio_id = wait_for_new_invoice(
                        clio, matter_ids, client_id, ids_before
                    )

                # 5. Patch invoice metadata
                clio.update_invoice(
                    clio_id, str(bill_number), bill_date, due_date, "draft", 0
                )
                print(
                    f"  Generated & updated Open AR bill {bill_number} → Clio ID {clio_id}"
                )

                # ----------------------------------------------------------
                # STEP 6 — Write to Manifest Immediately (In-Loop Save)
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

    print(f"\nSaved {total_saved} total generated Open AR bills in {manifest_path}")
    print(f"Time taken: {time.time() - time_start:.1f}s")


if __name__ == "__main__":
    file_path = "Files/Open AR balance invoices.xlsx"
    sheet_name = "2024"
    import_open_ar(file_path, sheet_name)
