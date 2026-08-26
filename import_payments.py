"""Record invoice payments in Clio UI via parallel Playwright processes."""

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


def clean_text(val: str) -> str:
    """Remove leading/trailing spaces and non-breaking spaces from strings."""
    if pd.isna(val) or str(val).strip().lower() == "nan":
        return ""
    return str(val).replace("\xa0", " ").strip()


def get_applied_identifiers(log_path: str) -> set:
    """Read the applied log and return a set of completed row numbers and internal IDs."""
    if not os.path.exists(log_path):
        return set()
    applied = set()
    with open(log_path, "r", encoding="utf-8") as f:
        for line in f:
            row_match = re.search(r"Row:\s*(\d+)", line)
            if row_match:
                applied.add(f"row_{row_match.group(1)}")
            id_match = re.search(r"Internal ID:\s*([^\s|]+)", line)
            if id_match and id_match.group(1).strip():
                applied.add(f"id_{id_match.group(1).strip()}")
    return applied


def process_chunk(chunk_data, worker_id, sheet_name, storage_state_data):
    """One worker: open invoices and submit payments from a DataFrame chunk."""
    time.sleep(random.uniform(0, 5))
    failed_import = []
    applied_log_path = f"Files/applied_payments_{sheet_name}.txt"
    failed_log_path = f"Files/failed_payments_{sheet_name}.txt"

    # Map deposit accounts from Excel to exact Clio Destination Account UI names
    account_map = {
        "TD General Account": "TD General Account",
        "1002 TD General Account": "TD General Account",
        "1002 TD General Acc": "TD General Account",
    }

    # Map Payment Methods from Excel to Clio Source options
    payment_method_map = {
        "Cheque": "Direct - Cheque",
        "CHK": "Direct - Cheque",
        "": "Other",
        "NSF/Reversed Payment": "Other",
        "Credit Memo": "Other",
        "Credit Card": "Other",
        "Electronic Funds Transfer": "Direct - EFT",
        "Direct Deposit": "Direct - EFT",
        "Wire Transfer": "Direct - Wire Transfer",
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(storage_state=storage_state_data)
        page = context.new_page()

        print(f"Worker {worker_id} started processing {len(chunk_data)} rows...")

        for index, row in chunk_data.iterrows():
            row_num = index + 2
            internal_id = clean_text(
                row.get("Internal ID") or row.get("Internal id") or row.get("ID", "")
            ).replace(".0", "")

            # Check if row or internal ID was already applied
            applied_set = get_applied_identifiers(applied_log_path)
            if f"row_{row_num}" in applied_set or (internal_id and f"id_{internal_id}" in applied_set):
                print(f"Worker {worker_id}: Skipping Row {row_num} (Internal ID: {internal_id}) - already applied.")
                continue

            client = clean_text(row.get("Client", ""))
            invoice_id = clean_text(row.get("Invoice", ""))
            invoice_id = re.sub(r"\.0$", "", invoice_id).strip()

            payment_date = clean_text(row.get("Date", ""))
            reference = clean_text(row.get("Check or reference no", ""))
            payer = clean_text(row.get("Payer/Payee", ""))
            description = clean_text(row.get("Description", ""))
            amount = row.get("Amount", 0)

            matter_number = clean_text(row.get("Matter number", ""))
            matter_number = re.sub(r"^MAT", "", matter_number, flags=re.IGNORECASE)
            matter_number = re.sub(r"\.0$", "", matter_number).strip()

            # --- PAYMENT SOURCE & DESTINATION ACCOUNT DETERMINATION ---
            account_type = clean_text(row.get("Account Type", "")).lower()
            is_trust = "trust" in account_type or sheet_name.lower() == "trust"

            if is_trust:
                # Rule 1: Trust Payment --> Use Account Source directly; ignore Payment Method
                payment_source = clean_text(row.get("Account Source", ""))

                # Use Account Destination column directly for Trust transfers
                raw_dest = clean_text(row.get("Account Destination", ""))
                account = account_map.get(raw_dest, raw_dest)
            else:
                # Rule 2: Operating Payment --> Preserved original logic
                payment_method = clean_text(row.get("Payment Method", ""))
                payment_source = payment_method_map.get(payment_method, "Direct Payment")

                raw_account = clean_text(row.get("Account", "")) or clean_text(row.get("Account Destination", ""))
                account = account_map.get(raw_account, raw_account)

            try:
                page.goto("https://ca.app.clio.com/nc#/bills")
                page.keyboard.press("Escape")

                # UI Buffer: Wait up to 30s for Search Input to appear
                search_box = page.locator('input[placeholder="Search by ID"]')
                search_box.wait_for(state="visible", timeout=30000)

                # Searching for invoice
                search_box.fill(invoice_id)
                search_box.press("Enter")
                page.wait_for_timeout(1000)

                # Bulletproof invoice link locator
                invoice_link = page.locator("table").get_by_role(
                    "link", name=re.compile(rf"#?{re.escape(invoice_id)}$", re.IGNORECASE)
                )

                if not invoice_link.is_visible():
                    invoice_link = page.locator(f'a:has-text("{invoice_id}")').first

                invoice_link.wait_for(state="visible", timeout=30000)
                invoice_link.click()

                # Add new payment
                page.locator("button").filter(has_text="More actions").click()
                page.get_by_role("menuitem", name="Record payment").click()
                page.wait_for_timeout(2000)

                # --- SELECT PAYMENT SOURCE ---
                page.locator("#source").get_by_role("button", name="select").click()
                page.wait_for_timeout(300)

                source_option = page.get_by_role("option", name=str(payment_source), exact=True)
                if source_option.is_visible():
                    source_option.click()
                else:
                    page.get_by_role("option", name=str(payment_source)).first.click()

                page.wait_for_timeout(300)

                # --- SET PAYMENT DATE ---
                page.get_by_role("combobox", name="Payment date").click()
                page.get_by_role("combobox", name="Payment date").fill(str(payment_date))
                page.locator(
                    ".payments-modal-container > span > th-row > th-column:nth-child(2)"
                ).first.click()

                # --- SELECT DESTINATION ACCOUNT ---
                if account:
                    deposit_container = page.locator("#destination")
                    deposit_input = deposit_container.get_by_role("combobox")

                    current_dest_val = clean_text(deposit_input.input_value())

                    # Only interact if the target account isn't already selected
                    if account.lower() not in current_dest_val.lower():
                        deposit_input.click()
                        deposit_input.press("ControlOrMeta+a")
                        deposit_input.press("Backspace")
                        deposit_input.fill(account)
                        page.wait_for_timeout(500)

                        target_option = page.get_by_role("option", name=account, exact=True)
                        if target_option.is_visible():
                            target_option.click()
                        elif page.get_by_role("option", name=account).first.is_visible():
                            page.get_by_role("option", name=account).first.click()

                    page.wait_for_timeout(300)

                # --- DIRECT PAYMENT AMOUNT FILLING ---
                target_amount = f"{abs(float(amount)):.2f}"

                payment_amount_input = page.get_by_role("spinbutton", name="Payment amount")
                if not payment_amount_input.is_visible():
                    payment_amount_input = page.locator('input[name="amount"]').first

                payment_amount_input.click()
                payment_amount_input.press("ControlOrMeta+a")
                payment_amount_input.press("Backspace")
                payment_amount_input.type(target_amount, delay=50)
                payment_amount_input.press("Tab")
                page.wait_for_timeout(500)

                current_val = (
                    payment_amount_input.input_value()
                    .replace("$", "")
                    .replace(",", "")
                    .strip()
                )
                if not current_val or float(current_val) == 0:
                    payment_amount_input.click()
                    payment_amount_input.press("ControlOrMeta+a")
                    payment_amount_input.press("Backspace")
                    payment_amount_input.fill(target_amount)
                    payment_amount_input.press("Tab")
                    page.wait_for_timeout(500)

                page.locator(
                    ".payments-modal-container > span > th-row > th-column:nth-child(2)"
                ).first.click()

                # --- OPTIONAL DETAILS ---
                page.get_by_role("textbox", name="Reference").click()
                page.get_by_role("textbox", name="Reference").fill(str(reference))

                page.get_by_role("textbox", name="Payer").click()
                page.get_by_role("textbox", name="Payer").fill(str(payer))

                page.get_by_role("textbox", name="Description").click()
                page.get_by_role("textbox", name="Description").fill(str(description))
                page.locator(
                    ".payments-modal-container > span > th-row > th-column:nth-child(2)"
                ).first.click()

                # --- VALIDATION CHECK ---
                expected_value = f"Total: ${float(amount):,.2f}"
                expect(page.get_by_role("table")).to_contain_text(expected_value)

                # --- SUBMIT ---
                page.get_by_role("button", name="Record payment").click()
                page.wait_for_timeout(3000)

                print(f"Worker {worker_id} ✔ Row {row_num} (Internal ID: {internal_id}) | Invoice {invoice_id} | Amount ${target_amount}")

                # LIVE SUCCESS RECORDING WITH INTERNAL ID & ROW NUM
                with open(
                    applied_log_path, "a", encoding="utf-8"
                ) as f:
                    f.write(
                        f"Row: {row_num} | Internal ID: {internal_id} | Invoice: {invoice_id} | Amount: ${target_amount} | Date: {payment_date}\n"
                    )

            except Exception as e:
                err_msg = str(e).replace("\n", " ")
                print(f"Worker {worker_id} ❌ Row {row_num} (Internal ID: {internal_id}) | Error on {invoice_id}: {err_msg}")

                # LIVE FAILURE RECORDING WITH INTERNAL ID & ROW NUM
                with open(
                    failed_log_path, "a", encoding="utf-8"
                ) as f:
                    f.write(
                        f"Row: {row_num} | Internal ID: {internal_id} | Invoice: {invoice_id} | Amount: ${amount} | Error: {err_msg}\n"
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

    print(f"Processing sheet {sheet_name} in {file_path}...")
    df = pd.read_excel(file_path, sheet_name=sheet_name)

    # Clean column headers
    df.columns = df.columns.astype(str).str.replace("\xa0", " ").str.strip()

    # Rename truncated columns from Excel template
    column_mapping = {
        "Payment Met": "Payment Method",
        "Paymer": "Payment Method",
        "Check or reference": "Check or reference no",
        "Check o": "Check or reference no",
        "Matter num": "Matter number",
        "Matter n": "Matter number",
        "Account T": "Account Type",
        "Account Destinat": "Account Destination",
        "Account destination": "Account Destination",
        "Payer/P": "Payer/Payee",
        "Internal id": "Internal ID",
        "ID": "Internal ID",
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
        "Internal ID",
        "Account",
        "Account Source",
        "Account Destination",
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

    for col in cols:
        data[col] = data[col].astype(str).apply(clean_text)

    if data.empty:
        print("No payments to process.")
        return

    print(f"Total Payments to Process: {len(data)}\n")

    # Split across parallel workers
    num_threads = 1
    chunk_size = int(np.ceil(len(data) / num_threads))
    chunks = [data.iloc[i : i + chunk_size] for i in range(0, len(data), chunk_size)]

    all_failed_imports = []

    with ProcessPoolExecutor(max_workers=num_threads) as executor:
        futures = []
        for i, chunk in enumerate(chunks):
            if len(chunk) > 0:
                futures.append(
                    executor.submit(
                        process_chunk, chunk, i + 1, sheet_name, storage_state_data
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
    export_cookies()  # Ensure cookies are exported before running the import
    file_path = "Files/Open AR Invoice Payments final Version.xlsx"
    sheet_name = "Sheet2"
    import_payments_parallel(file_path, sheet_name)