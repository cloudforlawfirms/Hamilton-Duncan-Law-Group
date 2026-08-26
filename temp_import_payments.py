"""Record invoice payments in Clio UI via parallel Playwright processes with Invoice/Amount/Date deduplication."""

from concurrent.futures import ProcessPoolExecutor
import json
import os
import random
import re
import time
from export_cookies import export_cookies  # Ensure this module is available
import numpy as np
import pandas as pd
from playwright.sync_api import expect, sync_playwright


def load_processed_payments(log_file_path: str) -> set:
    """Read ALL available applied payment log files and return a combined set of (Invoice, Amount, Date) tuples."""
    processed = set()

    # List ALL log files you want to check for duplicates
    possible_paths = [
        log_file_path,
        "Files/applied_payments_Invoice Payment.txt",
        "Files/applied_payments_Invoice Payment",
        "Files/applied_payments_oper.txt",
    ]

    pattern = re.compile(
        r"(?:Internal ID:\s*\d+\s*\|\s*)?Invoice:\s*(?P<inv>[^\|]+?)\s*\|\s*Amount:\s*\$(?P<amt>[\d\.\,]+)\s*\|\s*Date:\s*(?P<date>\S+)",
        re.IGNORECASE,
    )

    found_files = 0
    for path_to_check in possible_paths:
        if os.path.exists(path_to_check):
            found_files += 1
            print(f"🔍 Reading applied payment records from: {path_to_check}")
            with open(path_to_check, "r", encoding="utf-8") as f:
                for line in f:
                    match = pattern.search(line)
                    if match:
                        inv = match.group("inv").strip()
                        inv = re.sub(r"\.0$", "", inv)

                        amt_clean = float(match.group("amt").replace(",", "").strip())
                        amt_str = f"{abs(amt_clean):.2f}"

                        raw_date = match.group("date").strip()
                        date_clean = pd.to_datetime(raw_date, errors="coerce")
                        date_str = (
                            date_clean.strftime("%Y-%m-%d")
                            if pd.notna(date_clean)
                            else raw_date
                        )

                        processed.add((inv, amt_str, date_str))

    if found_files == 0:
        print(f"⚠️ No existing log files found. Pre-filter will skip 0 rows.")

    print(f"Loaded {len(processed)} total unique applied payment record(s) into memory.")
    return processed


def process_chunk(
    chunk_data, worker_id, sheet_name, storage_state_data, applied_log_path
):
    """One worker: open invoices and submit payments from a DataFrame chunk."""
    time.sleep(random.uniform(0, 5))
    failed_import = []

    # Reload processed set locally per worker process
    processed_payments = load_processed_payments(applied_log_path)

    # Map deposit accounts from Excel to exact Clio Destination Account UI names
    account_map = {
        "General Acct - CAD": "General Acct - CAD",
        "Line of Credit Acct - CAD": "Line of Credit Acct - CAD",
        "E-Reg Acct -CAD": "E-reg Acct - CAD",
        "RBC General 1009075": "RBC General 1009075",
        "RBC LOC 1003185": "RBC LOC 1003185",
        "General Bank - LOC": "General Bank - LOC",
    }

    # Map Payment Methods from Excel to Clio Source options
    payment_method_map = {
        "Cheque": "Direct - Cheque",
        "CHK": "Direct - Cheque",
        "EFT": "Direct - EFT",
        "Electronic Funds Transfer": "Direct - EFT",
        "Direct Deposit": "Direct - EFT",
        "Transfer": "Direct - Wire transfer",
        "Wire Transfer": "Direct - Wire Transfer",
        "Credit Card": "Other",
        "Credit Memo": "Other",
        "NSF/Reversed Payment": "Other",
        "NULL": "Other",
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(storage_state=storage_state_data)
        page = context.new_page()

        print(f"Worker {worker_id} started processing {len(chunk_data)} rows...")

        for index, row in chunk_data.iterrows():
            client = row["Client"]
            invoice_id = str(row["Invoice"]).strip()
            invoice_id = re.sub(r"\.0$", "", invoice_id).strip()

            amount = row["Amount"]
            target_amount = f"{abs(float(amount)):.2f}"

            # Format Date cleanly YYYY-MM-DD
            dt_val = pd.to_datetime(row["Date"], errors="coerce")
            payment_date = (
                dt_val.strftime("%Y-%m-%d")
                if pd.notna(dt_val)
                else str(row["Date"]).strip()
            )

            # --- DEDUPLICATION CHECK (Invoice, Amount, Date) ---
            if (invoice_id, target_amount, payment_date) in processed_payments:
                print(
                    f"Worker {worker_id} ⏩ Skipping Invoice {invoice_id} | ${target_amount} | {payment_date} (Already Applied)"
                )
                continue

            raw_account = str(row["Account"]).strip()
            account = account_map.get(raw_account, raw_account)

            payment_method = str(row["Payment Method"]).strip()

            payment_source = (
                "Trust Account ISCU (Matter)"
                if str(row["Account Type"]).lower() == "trust"
                else payment_method_map.get(payment_method, "Direct Payment")
            )

            # --- BULLETPROOF REFERENCE COLUMN EXTRACTOR ---
            reference = ""
            for ref_col in [
                "Check or reference no",
                "Check or Reference No",
                "Check or Reference no",
                "Check or Reference",
                "Check or reference",
                "Check",
            ]:
                if (
                    ref_col in row
                    and str(row[ref_col]).strip() != ""
                    and str(row[ref_col]).strip().lower() != "nan"
                ):
                    reference = str(row[ref_col]).strip()
                    break

            payer = row["Payer/Payee"]
            description = row["Description"]

            matter_number = str(row["Matter number"]).strip()
            matter_number = re.sub(r"^MAT", "", matter_number, flags=re.IGNORECASE)
            matter_number = re.sub(r"\.0$", "", matter_number).strip()

            try:
                page.goto("https://ca.app.clio.com/nc#/bills")
                page.keyboard.press("Escape")

                # UI Buffer: Wait up to 30s for Search Input to appear
                search_box = page.locator('input[placeholder="Search by ID"]')
                search_box.wait_for(state="visible", timeout=30000)

                # Searching for invoice
                search_box.fill(invoice_id)
                search_box.press("Enter")

                # Wait and click invoice
                invoice_link = page.locator(f'a:has-text("{invoice_id}")')
                invoice_link.wait_for(state="visible", timeout=30000)
                invoice_link.click()

                # Add new payment
                page.locator("button").filter(has_text="More actions").click()
                page.get_by_role("menuitem", name="Record payment").click()
                page.wait_for_timeout(2000)

                # Select Source
                page.locator("#source").get_by_role("button", name="select").click()
                page.get_by_role("option", name=str(payment_source), exact=True).click()

                # Set Payment Date
                page.get_by_role("combobox", name="Payment date").click()
                page.get_by_role("combobox", name="Payment date").fill(
                    str(payment_date)
                )
                page.locator(
                    ".payments-modal-container > span > th-row > th-column:nth-child(2)"
                ).first.click()

                # Select Destination Account
                deposit_input = page.locator("#destination").get_by_role("combobox")
                deposit_input.click()
                deposit_input.fill(account)
                page.wait_for_timeout(300)
                deposit_input.press("Enter")

                # --- BULLETPROOF AMOUNT FILLING ---
                top_amount_input = page.get_by_role("spinbutton", name="Payment amount")
                top_amount_input.click()
                top_amount_input.press("ControlOrMeta+a")
                top_amount_input.press("Backspace")
                top_amount_input.fill("0")
                page.wait_for_timeout(300)

                row_selector = page.get_by_role("row", name=matter_number).get_by_role(
                    "spinbutton"
                )
                if not row_selector.is_visible():
                    row_selector = (
                        page.locator(".payments-modal-container")
                        .get_by_role("spinbutton")
                        .nth(1)
                    )

                row_selector.click()
                row_selector.press("ControlOrMeta+a")
                row_selector.press("Backspace")
                row_selector.fill(target_amount)
                row_selector.press("Tab")
                page.wait_for_timeout(500)

                # Re-verify value took effect
                current_val = (
                    row_selector.input_value().replace("$", "").replace(",", "").strip()
                )
                if not current_val or float(current_val) == 0:
                    row_selector.click()
                    row_selector.fill(target_amount)
                    row_selector.press("Tab")
                    page.wait_for_timeout(500)

                page.locator(
                    ".payments-modal-container > span > th-row > th-column:nth-child(2)"
                ).first.click()

                # Optional Details
                page.get_by_role("textbox", name="Reference").click()
                page.get_by_role("textbox", name="Reference").fill(str(reference))

                page.get_by_role("textbox", name="Payer").click()
                page.get_by_role("textbox", name="Payer").fill(str(payer))

                page.get_by_role("textbox", name="Description").click()
                page.get_by_role("textbox", name="Description").fill(str(description))
                page.locator(
                    ".payments-modal-container > span > th-row > th-column:nth-child(2)"
                ).first.click()

                # Validation Check
                expected_value = f"Total: ${abs(float(amount)):,.2f}"
                expect(page.get_by_role("table")).to_contain_text(expected_value)

                # Submit
                page.get_by_role("button", name="Record payment").click()
                page.wait_for_timeout(3000)

                print(
                    f"Worker {worker_id} ✔ Applied payment for Invoice {invoice_id} | ${target_amount}"
                )

                # LIVE SUCCESS RECORDING
                with open(applied_log_path, "a", encoding="utf-8") as f:
                    f.write(
                        f"Invoice: {invoice_id} | Amount: ${target_amount} | Date: {payment_date}\n"
                    )

                processed_payments.add((invoice_id, target_amount, payment_date))

            except Exception as e:
                err_msg = str(e).replace("\n", " ")
                print(
                    f"Worker {worker_id} ❌ Error on Invoice {invoice_id}. Detail: {err_msg}"
                )

                # LIVE FAILURE RECORDING
                with open(
                    f"Files/failed_payments_{sheet_name}.txt", "a", encoding="utf-8"
                ) as f:
                    f.write(
                        f"Invoice: {invoice_id} | Amount: ${amount} | Error: {err_msg}\n"
                    )

                failed_import.append(row)

        browser.close()
    return failed_import


def import_payments_parallel(file_path, sheet_name):
    """Load state.json, chunk sheet, run process_chunk workers, save failures."""
    if not os.path.exists("state.json"):
        print("Error: state.json not found. Please run your login script first.")
        return

    with open("state.json", "r") as f:
        storage_state_data = json.load(f)

    os.makedirs("Files", exist_ok=True)
    applied_log_path = f"Files/applied_payments_{sheet_name}.txt"

    print(f"Processing sheet {sheet_name} in {file_path}...")
    df = pd.read_excel(file_path, sheet_name=sheet_name)

    # Strip whitespace from column headers
    df.columns = df.columns.astype(str).str.strip()

    # Rename truncated/varying columns from Excel template
    column_mapping = {
        "Payment Met": "Payment Method",
        "Check or reference": "Check or reference no",
        "Check or Reference": "Check or reference no",
        "Check or Reference No": "Check or reference no",
        "Check or Reference no": "Check or reference no",
        "Check": "Check or reference no",
        "Matter num": "Matter number",
    }
    df.rename(columns=column_mapping, inplace=True)

    data = df[df["Invoice"].notna()].copy()

    # Format Date cleanly YYYY-MM-DD
    if "Date" in data.columns:
        data["Date"] = (
            pd.to_datetime(data["Date"], errors="coerce")
            .dt.strftime("%Y-%m-%d")
            .fillna("")
        )

    cols = [
        "Account",
        "Amount",
        "Date",
        "Client",
        "Matter number",
        "Source/Destination",
        "Payer/Payee",
        "Payment Method",
        "Check or reference no",
        "Description",
        "Invoice",
        "Account Type",
    ]

    for col in cols:
        if col not in data.columns:
            data[col] = ""

    data[cols] = data[cols].fillna("").astype(str)

    if data.empty:
        print("No payments to process.")
        return

    # PRE-FILTER: Drop already processed rows by (Invoice, Amount, Date)
    already_processed = load_processed_payments(applied_log_path)
    if already_processed:
        initial_count = len(data)

        def is_processed(row):
            inv = re.sub(r"\.0$", "", str(row["Invoice"]).strip())

            # Clean amount to strict 2-decimal string
            try:
                amt = f"{abs(float(row['Amount'])):.2f}"
            except (ValueError, TypeError):
                amt = "0.00"

            # Clean date to YYYY-MM-DD
            dt_val = pd.to_datetime(row["Date"], errors="coerce")
            dt_str = (
                dt_val.strftime("%Y-%m-%d")
                if pd.notna(dt_val)
                else str(row["Date"]).strip()
            )

            return (inv, amt, dt_str) in already_processed

        data["_is_applied"] = data.apply(is_processed, axis=1)
        data = data[~data["_is_applied"]].drop(columns=["_is_applied"])

        skipped = initial_count - len(data)
        print(f"Pre-filter: Skipped {skipped} payment(s) logged in applied payments file.")

    if data.empty:
        print("All payments in this sheet have already been applied!")
        return

    print(f"Total Payments Remaining to Process: {len(data)}\n")

    # Split across parallel workers
    num_threads = 4
    chunk_size = int(np.ceil(len(data) / num_threads))
    chunks = [data.iloc[i : i + chunk_size] for i in range(0, len(data), chunk_size)]

    all_failed_imports = []

    with ProcessPoolExecutor(max_workers=num_threads) as executor:
        futures = []
        for i, chunk in enumerate(chunks):
            if len(chunk) > 0:
                futures.append(
                    executor.submit(
                        process_chunk,
                        chunk,
                        i + 1,
                        sheet_name,
                        storage_state_data,
                        applied_log_path,
                    )
                )

        for future in futures:
            failed = future.result()
            if failed:
                all_failed_imports.extend(failed)

    if all_failed_imports:
        print(f"\n{len(all_failed_imports)} payments failed to upload.")
        print(f"  - Live failures appended to: Files/failed_payments_{sheet_name}.txt")
        print(
            f"  - Clean Excel error log saved to: Files/failed_payments_{sheet_name}.xlsx"
        )
        pd.DataFrame(all_failed_imports).to_excel(
            f"Files/failed_payments_{sheet_name}.xlsx", index=False
        )
    else:
        print("\nPayment upload finished successfully with 0 errors.")


if __name__ == "__main__":
    file_path = "Files/Invoice payments reconciled Part 1 - To Shiv.xlsx"
    sheet_name = "Trust"
    export_cookies()  # Ensure cookies are exported before running the import
    import_payments_parallel(file_path, sheet_name)