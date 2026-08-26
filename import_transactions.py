"""Create bank transactions in Clio (Canada) dynamically routed by Account number."""

import json
import os
import random
import time
from concurrent.futures import ProcessPoolExecutor
from dotenv import load_dotenv
import numpy as np
import pandas as pd
from playwright.sync_api import TimeoutError, sync_playwright

from export_cookies import export_cookies

load_dotenv()

# Account Number -> Clio Bank Account URL Mapping
ACCOUNT_MAP = {
    "1116 Prospera Pooled Trust Account": "https://ca.app.clio.com/nc/#/bank_accounts/363507/transactions",
    "1190 TD USD Pooled Trust Account": "https://ca.app.clio.com/nc/#/bank_accounts/363465/transactions",
    "1107 TD Pooled Trust Account": "https://ca.app.clio.com/nc/#/bank_accounts/361266/transactions",
    "1101 BMO Pooled Trust Account": "https://ca.app.clio.com/nc/#/bank_accounts/361974/transactions",
    "1110 CIBC Pooled Trust Account": "https://ca.app.clio.com/nc/#/bank_accounts/361980/transactions",
    "1102 RBC Pooled Trust Account": "https://ca.app.clio.com/nc/#/bank_accounts/361977/transactions",
}


def process_transaction_chunk(chunk_data, worker_id, storage_state_data):
    """Enter each row as a new transaction on its corresponding bank account page."""
    failed_import = []
    count = 0
    length = len(chunk_data)

    # Stagger start to prevent simultaneous API load spikes
    time.sleep(random.uniform(0, 3))

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(storage_state=storage_state_data)
        page = context.new_page()

        print(f"Worker {worker_id} started processing {length} rows...")

        for index, row in chunk_data.iterrows():
            # Standardize data extraction
            account_code = (
                str(row.get("Account", "")).strip().replace(".0", "")
            )
            amount = str(row.get("Amount", "")).strip()
            date = str(row.get("Date", "")).strip()

            # Support column headers: 'Matter number' or 'Matter num'
            matter = str(
                row.get("Matter number") or row.get("Matter num") or ""
            ).strip()

            source = str(row.get("Source/Destination", "")).strip()
            payer = str(row.get("Payer/Payee", "")).strip()
            payment_method = str(row.get("Payment Method", "")).strip()

            # Support column headers: 'Check or reference no' or 'Check or reference'
            reference_no = str(
                row.get("Check or reference no")
                or row.get("Check or reference")
                or ""
            ).strip()
            description = str(row.get("Description", "")).strip()

            # Dynamic Bank URL Routing
            bank_url = ACCOUNT_MAP.get(account_code)
            if not bank_url:
                print(
                    f"Worker {worker_id} Failed on row {index}: Unknown account code '{account_code}'"
                )
                failed_import.append(row)
                continue

            try:
                # Direct navigation to the target bank account page
                page.goto(bank_url, wait_until="domcontentloaded")
                page.keyboard.press("Escape")

                new_trans_btn = page.get_by_role("button", name="New transaction").last
                new_trans_btn.wait_for(state="visible", timeout=15000)
                new_trans_btn.click()

                # 1. Fill Amount
                page.get_by_role("spinbutton", name="Amount").fill(amount)

                # 2. Fill Date
                date_box = page.get_by_role("combobox", name="Date", exact=True)
                date_box.click()
                date_box.fill(date)
                page.get_by_role("dialog").get_by_text("New transaction").click()

                # 3. Fill Matter (with sequential typing & async search waiting)
                if matter:
                    matter_box = page.get_by_role("combobox", name="Matter select")
                    matter_box.click()

                    # Type sequentially with a 100ms delay per key to fire Clio search listeners
                    matter_box.press_sequentially(matter, delay=100)

                    # Wait for Clio's dropdown options to populate via API
                    option = page.get_by_role("option", name=matter).first
                    try:
                        # Wait up to 5 seconds for the specific matter option to show up
                        option.wait_for(state="visible", timeout=5000)
                        option.click()
                    except TimeoutError:
                        # Fallback: Wait for any dropdown result item to appear and click it or press Enter
                        generic_option = page.locator("div[role='option'], li[role='option']").first
                        if generic_option.is_visible(timeout=3000):
                            generic_option.click()
                        else:
                            page.wait_for_timeout(500)
                            matter_box.press("Enter")

                # 4. Fill Remaining Form Fields
                page.get_by_role("textbox", name="Source/Destination").fill(source)
                page.get_by_role("textbox", name="Payer/Payee").fill(payer)
                page.get_by_role("textbox", name="Payment method").fill(payment_method)
                page.get_by_role("textbox", name="Check or reference no.").fill(reference_no)
                page.get_by_role("textbox", name="Description").fill(description)

                # 5. Validation Check
                entered_amount = page.get_by_role("spinbutton", name="Amount").input_value()
                if float(entered_amount) != float(amount):
                    raise ValueError(f"Amount mismatch: {entered_amount} != {amount}")

                # 6. Save Transaction
                save_button = page.get_by_role("button", name="Record transaction")
                save_button.click()
                save_button.wait_for(state="hidden", timeout=15000)

                count += 1
                print(
                    f"Worker {worker_id}: {count}/{length} completed | Account {account_code} | Matter {matter} | Amount ${amount}"
                )

            except Exception as e:
                print(
                    f"Worker {worker_id} Failed on row {index} (Account: {account_code}, Matter: {matter}): {str(e)}"
                )
                failed_import.append(row)
                continue

        browser.close()
    return failed_import


def import_transactions_parallel(file_path, sheet_name):
    """Chunk Excel and run process_transaction_chunk in ProcessPoolExecutor."""
    # 1. Load authentication state
    if not os.path.exists("state.json"):
        print("Error: 'state.json' not found. Run export_cookies() first!")
        return

    with open("state.json", "r", encoding="utf-8") as f:
        storage_state_data = json.load(f)

    # 2. Prepare Data
    df = pd.read_excel(file_path, sheet_name=sheet_name, dtype=str)

    # Strip column header whitespaces
    df.columns = df.columns.astype(str).str.strip()

    # Fill NaNs with empty strings
    df = df.fillna("").astype(str)

    # 3. Split into chunks for parallel execution
    num_workers = 1  # Adjust worker count as needed (e.g., 2-4 processes)
    total_rows = len(df)
    chunk_size = int(np.ceil(total_rows / num_workers))
    chunks = [df.iloc[i : i + chunk_size] for i in range(0, total_rows, chunk_size)]

    all_failed = []
    print(f"Launching {num_workers} parallel process(es) for {total_rows} rows...")

    # 4. Execute workers
    with ProcessPoolExecutor(max_workers=num_workers) as executor:
        futures = []
        for i, chunk in enumerate(chunks):
            if len(chunk) > 0:
                futures.append(
                    executor.submit(
                        process_transaction_chunk,
                        chunk,
                        i + 1,
                        storage_state_data,
                    )
                )

        for future in futures:
            result = future.result()
            if result:
                all_failed.extend(result)

    # 5. Export Failure Log
    if all_failed:
        failed_path = f"Files/failed_transactions_{sheet_name}.xlsx"
        pd.DataFrame(all_failed).to_excel(failed_path, index=False)
        print(f"Completed with {len(all_failed)} failures. Saved to '{failed_path}'.")
    else:
        print("✔ All transactions uploaded successfully!")


if __name__ == "__main__":
    export_cookies()
    import_transactions_parallel(
        "Files/Trust deposit before 2024 - For Open AR invoices only.xlsx", "Trust deposit before 2024"
    )