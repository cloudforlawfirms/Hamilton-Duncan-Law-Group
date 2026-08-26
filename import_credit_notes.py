"""Parallel Playwright workers to post credit notes using state.json session."""

import os
import pandas as pd
import numpy as np
import json
import time
import random
import re
from export_cookies import export_cookies
from concurrent.futures import ProcessPoolExecutor
from playwright.sync_api import sync_playwright
from dotenv import load_dotenv

load_dotenv()


def process_credit_chunk(chunk_data, worker_id, storage_state_data):
    """Process one dataframe chunk in a separate process/browser."""
    failed_credits = []

    # Stagger starts to prevent browsers hitting Clio at the exact same microsecond
    time.sleep(random.uniform(0, 5))

    with sync_playwright() as p:
        # Launch visible browser window (headless=False) so you can interact if login is needed
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(storage_state=storage_state_data)
        page = context.new_page()

        print(f"Worker {worker_id} processing {len(chunk_data)} credit notes...")

        for index, row in chunk_data.iterrows():
            invoice_number = str(row["Invoice Number"]).strip()
            matter_number = str(row["Matter Number"]).strip()
            date = str(row["Date"]).strip()
            description = str(row["Description"]).strip()

            try:
                credit_amount = f"{float(row['Credit']):.2f}"
            except ValueError:
                credit_amount = "0.00"

            try:
                #page.goto("https://ca.app.clio.com/nc#/bills")
                page.goto("https://ca.app.clio.com/nc/#/bills?type=%7B%22value%22:%22%22%7D&state=%7B%22value%22:%22awaiting_payment%22%7D")
                page.keyboard.press("Escape")

                # --- DYNAMIC UI/LOGIN BUFFER ---
                # Waits up to 30 seconds for search bar to appear (allows time for login/page load)
                # Proceeds IMMEDIATELY the millisecond the element appears
                search_box = page.locator('input[placeholder="Search by ID"]')
                search_box.wait_for(state="visible", timeout=30000)

                # Searching for invoice
                search_box.fill(str(invoice_number))
                search_box.press("Enter")

                # Wait and click invoice
                invoice_link = page.locator(f'a:has-text("{invoice_number}")')
                invoice_link.wait_for(state="visible", timeout=30000)
                invoice_link.click()

                page.get_by_text("Credit notes").click()
                page.get_by_role("button", name="Record payment").click()

                page.get_by_role("combobox", name="Date").fill(date)
                page.get_by_text("New credit note").click()

                # Description row
                page.get_by_role("row", name=matter_number).get_by_role(
                    "textbox"
                ).click()
                page.get_by_role("row", name=matter_number).get_by_role("textbox").fill(
                    description
                )

                # Credit Amount row
                page.get_by_title("New credit note").click()
                page.get_by_role("row", name=matter_number).get_by_role(
                    "spinbutton"
                ).click()
                page.get_by_role("row", name=matter_number).get_by_role(
                    "spinbutton"
                ).fill(credit_amount)
                page.get_by_text("New credit note").click()

                entered_amount = (
                    page.get_by_role("row", name=matter_number)
                    .get_by_role("spinbutton")
                    .input_value()
                )
                if float(entered_amount) != float(credit_amount):
                    raise ValueError(
                        f"Amount mismatch: {entered_amount} != {credit_amount}"
                    )

                # Save and wait for modal to close
                save_button = page.get_by_role("button", name="Save credit note")
                save_button.click()
                save_button.wait_for(state="hidden", timeout=30000)

                print(f"Worker {worker_id} ✔ Applied credit to {invoice_number}")

                # LIVE SUCCESS RECORDING
                with open("Files/applied_credit_notes.txt", "a", encoding="utf-8") as f:
                    f.write(f"{invoice_number}\n")

            except Exception as e:
                err_msg = str(e).replace("\n", " ")
                print(
                    f"Worker {worker_id} ❌ Failed Invoice {invoice_number}: {err_msg}"
                )

                # LIVE FAILURE RECORDING
                with open("Files/failed_credit_notes.txt", "a", encoding="utf-8") as f:
                    f.write(
                        f"Invoice: {invoice_number} | Matter: {matter_number} | Amount: ${credit_amount} | Error: {err_msg}\n"
                    )

                failed_credits.append(row)

        browser.close()
    return failed_credits


def credit_notes_parallel(file_path, sheet_name):
    """Split Excel rows across processes; write live text errors & final failed_credit_notes.xlsx."""
    if not os.path.exists("state.json"):
        print("Error: state.json not found. Please run your login script first.")
        return

    with open("state.json", "r") as f:
        storage_state_data = json.load(f)

    # Ensure Files folder exists
    os.makedirs("Files", exist_ok=True)

    print(f"Starting Parallel Credit Note Import from {file_path} [{sheet_name}]")

    # 1. Read Excel raw data
    data_raw = pd.read_excel(file_path, sheet_name=sheet_name)
    data_raw.columns = data_raw.columns.astype(str).str.strip()

    def get_col_value(row, possible_names):
        for name in possible_names:
            for col in row.index:
                if col.lower() == name.lower():
                    return row[col]
        return ""

    processed_rows = []
    for idx, row in data_raw.iterrows():
        inv_num = str(get_col_value(row, ["Invoice Number", "Invoice ID"])).strip()
        matter_num = str(
            get_col_value(row, ["Matter ID", "Matter Number", "Matter"])
        ).strip()

        # Clean Matter Number (e.g. MAT8563 -> 8563)
        cleaned_matter = re.sub(r"^MAT", "", matter_num, flags=re.IGNORECASE)
        cleaned_matter = re.sub(r"\.0$", "", cleaned_matter).strip()

        cr_date = get_col_value(row, ["Credit Note Date", "Date"])
        cr_amount = get_col_value(
            row, ["Credit Note Amount", "Credit Amount", "Credit"]
        )
        cr_num = str(
            get_col_value(row, ["Credit Note Number", "Credit Note ID"])
        ).strip()

        description = (
            f"Credit Note {cr_num}"
            if cr_num and cr_num.lower() != "nan"
            else "Credit Note"
        )

        if inv_num and inv_num.lower() != "nan" and cr_amount:
            try:
                amt_float = float(
                    str(cr_amount).replace("$", "").replace(",", "").strip()
                )
                if amt_float > 0:
                    processed_rows.append(
                        {
                            "Invoice Number": inv_num,
                            "Matter Number": cleaned_matter,
                            "Date": cr_date,
                            "Credit": amt_float,
                            "Description": description,
                        }
                    )
            except ValueError:
                continue

    print(f"Raw rows read from Excel: {len(data_raw)}")
    print(f"Valid credit note rows parsed: {len(processed_rows)}")
    data = pd.DataFrame(processed_rows)

    # Format Date to YYYY-MM-DD
    if not data.empty and "Date" in data.columns:
        data["Date"] = (
            pd.to_datetime(data["Date"], errors="coerce")
            .dt.strftime("%Y-%m-%d")
            .fillna("")
        )

    # 2. Skip already applied credit notes
    skip_invoices = set()
    if os.path.exists("Files/applied_credit_notes.txt"):
        with open("Files/applied_credit_notes.txt", "r", encoding="utf-8") as f:
            skip_invoices = {line.strip() for line in f if line.strip()}

    data = data[~data["Invoice Number"].astype(str).isin(skip_invoices)].copy()

    if data.empty:
        print("No new credit notes to process.")
        return

    print(
        f"Total Credit Notes to Process: {len(data)} (Skipped: {len(skip_invoices)})\n"
    )

    # 3. Setup Chunks for Workers
    num_workers = 10
    total_rows = len(data)
    chunk_size = int(np.ceil(total_rows / num_workers))
    chunks = [data.iloc[i : i + chunk_size] for i in range(0, total_rows, chunk_size)]

    all_failed = []

    # 4. Execute using ProcessPoolExecutor
    with ProcessPoolExecutor(max_workers=num_workers) as executor:
        futures = []
        for i, chunk in enumerate(chunks):
            if not chunk.empty:
                futures.append(
                    executor.submit(
                        process_credit_chunk, chunk, i + 1, storage_state_data
                    )
                )

        for future in futures:
            try:
                result = future.result()
                if result:
                    all_failed.extend(result)
            except Exception as e:
                print(f"A process worker crashed: {e}")

    # 5. Output Summary
    if all_failed:
        pd.DataFrame(all_failed).to_excel("Files/failed_credit_notes.xlsx", index=False)
        print(f"\nImport finished with {len(all_failed)} errors.")
        print("  - Live failures appended to: Files/failed_credit_notes.txt")
        print("  - Clean Excel error log saved to: Files/failed_credit_notes.xlsx")
    else:
        print("\nImport finished successfully with 0 errors.")


if __name__ == "__main__":
    export_cookies()

    file_path = (
        "Files/3. Part Payments as write off.xlsx"  # Replace with actual input file
    )
    sheet_name = "Part payment"  # Replace with actual sheet name
    credit_notes_parallel(file_path, sheet_name)

    file_path = (
        "Files/3. Part Payments as write off.xlsx"  # Replace with actual input file
    )
    sheet_name = "final"  # Replace with actual sheet name
    credit_notes_parallel(file_path, sheet_name)
