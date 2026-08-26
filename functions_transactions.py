"""Enter or remove bank transactions in Clio via Playwright across multiple accounts."""

import os
from dotenv import load_dotenv
import numpy as np
import pandas as pd
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

load_dotenv()
USER_DATA_DIR = os.getenv("USER_DATA_DIR")

ACCOUNT_MAP = {
    "1104": "https://ca.app.clio.com/nc/#/bank_accounts/362736/transactions",
    "1140": "https://ca.app.clio.com/nc/#/bank_accounts/363261/transactions"
}


def transfer_transactions():
    """Upload non-invoice trust adjustments from Excel to a bank account."""
    sheet_name = "2020 - Trust Adjustments"

    # cleaning the data
    df = pd.read_excel(
        "Files/invoice_payments.xlsx", sheet_name=sheet_name, dtype=str
    )
    data = df[df["Invoice"].isna()].copy()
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
    ]

    data[cols] = data[cols].fillna("").astype(str)
    count = 0
    length = len(data)
    failed_import = []

    with sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(
            USER_DATA_DIR, headless=False
        )

        page = browser.new_page()

        # Updated to CA domain
        page.goto(
            "https://ca.app.clio.com/nc/#/bank_accounts/362730/transactions",
            wait_until="domcontentloaded",
        )

        for index, row in data.iterrows():
            amount = row["Amount"]
            date = row["Date"]
            matter = row["Matter number"]
            source = row["Source/Destination"]
            payer = row["Payer/Payee"]
            payment_method = row["Payment Method"]
            reference_no = row["Check or reference no"]
            description = row["Description"]
            account = row["Account"]

            try:
                page.click('button:has-text("New transaction")')
                page.wait_for_timeout(1000)

                # amount filled
                amount_box = page.get_by_role("spinbutton", name="Amount")
                amount_box.fill(amount)

                page.get_by_role("combobox", name="Date", exact=True).click()
                page.get_by_role("combobox", name="Date", exact=True).fill(date)
                page.get_by_role("combobox", name="Date", exact=True).press(
                    "Enter"
                )

                # account filled
                page.get_by_role("combobox", name="Account").click()
                page.get_by_role("combobox", name="Account").fill(account)
                page.wait_for_timeout(1000)
                page.get_by_role("combobox", name="Account").press("Enter")

                # matter filled
                page.get_by_role("combobox", name="Matter select").click()
                page.get_by_role("combobox", name="Matter select").type(matter)
                page.wait_for_timeout(1000)
                page.get_by_role("combobox", name="Matter select").press(
                    "Enter"
                )

                # source filled
                page.get_by_role("textbox", name="Source/Destination").click()
                page.get_by_role("textbox", name="Source/Destination").fill(
                    source
                )

                # payer filled
                page.get_by_role("textbox", name="Payer/Payee").click()
                page.get_by_role("textbox", name="Payer/Payee").fill(payer)

                # payment method filled
                page.get_by_role("textbox", name="Payment Method").click()
                page.get_by_role("textbox", name="Payment Method").fill(
                    payment_method
                )

                # check filled
                page.get_by_role(
                    "textbox", name="Check or reference no."
                ).click()
                page.get_by_role(
                    "textbox", name="Check or reference no."
                ).fill(reference_no)

                # description filled
                page.get_by_role("textbox", name="Description").click()
                page.get_by_role("textbox", name="Description").fill(
                    description
                )

                page.get_by_role("button", name="Record transaction").click()
                page.wait_for_timeout(1000)
                count += 1
                print(f"{count} out of {length} uploaded")
            except PlaywrightTimeoutError:
                print("Timeout Error, skipping upload")
                failed_import.append(row)
                page.get_by_role("button", name="Close Modal").click()
                continue

            except Exception as e:
                print("Unexpected error, skipping upload")
                failed_import.append(row)
                page.get_by_role("button", name="Close Modal").click()
                continue

        browser.close()
        if failed_import:
            pd.DataFrame(failed_import).to_excel(
                f"Files/failed_transactions_{sheet_name}.xlsx", index=False
            )

        print("Upload completed")


def delete_transactions(accounts_to_process: list[str] = None) -> None:
    """Delete visible transactions across a list of bank account numbers or URLs.

    :param accounts_to_process: List of account numbers (e.g. ['1140', '1106'])
    or full URLs.
                                If None or empty, deletes across ALL accounts in
                                ACCOUNT_MAP.
    """
    targets = []
    if not accounts_to_process:
        targets = list(ACCOUNT_MAP.items())
    else:
        for item in accounts_to_process:
            item_str = str(item).strip()
            if item_str in ACCOUNT_MAP:
                targets.append((item_str, ACCOUNT_MAP[item_str]))
            elif item_str.startswith("http"):
                targets.append(("Custom URL", item_str))
            else:
                print(f"⚠️ Warning: Account '{item_str}' not found in ACCOUNT_MAP. Skipping.")

    if not targets:
        print("No valid accounts to process.")
        return

    print(f"Starting bulk deletion process across {len(targets)} account(s)...")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch_persistent_context(
            USER_DATA_DIR, headless=False
        )
        page = browser.new_page()

        for acc_id, bank_url in targets:
            print(f"\n==========================================")
            print(f" Processing Account: {acc_id}")
            print(f" URL: {bank_url}")
            print(f"==========================================")

            page.goto(bank_url, wait_until="domcontentloaded")
            page.keyboard.press("Escape")

            deleted_count = 0

            while True:
                try:
                    more_actions_btn = (
                        page.get_by_role("row")
                        .get_by_label("More actions")
                        .first
                    )

                    more_actions_btn.wait_for(state="visible", timeout=4000)
                    more_actions_btn.click()

                    delete_menu_item = page.get_by_role("menuitem", name="Delete")
                    delete_menu_item.wait_for(state="visible", timeout=3000)
                    delete_menu_item.click()

                    confirm_delete_btn = page.locator(
                        "[data-test='bank-transaction-delete-modal']"
                    ).get_by_role("button", name="Delete")
                    confirm_delete_btn.wait_for(state="visible", timeout=3000)
                    confirm_delete_btn.click()

                    confirm_delete_btn.wait_for(state="hidden", timeout=5000)
                    page.wait_for_timeout(500)

                    deleted_count += 1
                    print(f"  [{acc_id}] Deleted transaction #{deleted_count}")

                except Exception:
                    print(f"  ✔ Finished Account {acc_id}. Total deleted: {deleted_count}")
                    break

        browser.close()
        print("\n🎉 Bulk deletion complete across all specified accounts!")


if __name__ == "__main__":
    # Pass a list of account keys e.g. delete_transactions(["1140", "1101"])
    # Or leave empty to automatically run across all accounts in ACCOUNT_MAP:
    delete_transactions()