import os
import time
import re
from export_cookies import export_cookies
from playwright.sync_api import sync_playwright
from dotenv import load_dotenv

load_dotenv()
USER_DATA_DIR = os.getenv("USER_DATA_DIR")

# Define target components to feed the masked inputs sequentially
TARGET_YEAR = "2026"
TARGET_MONTH = "07"
TARGET_DAY = "01"


def search_and_modify_bill_dates(page, bill_number: str) -> bool:
    """
    Finds a bill via the 'Search by ID' bar, navigates into its auto-save edit page,
    and walks through the masked date field components using segmented Tab keys.
    """
    print(f"\n[START] Processing Bill ID: {bill_number}")

    try:
        # 1. Land cleanly on the main bills page dashboard with the "All" state filter active
        page.goto(
            "https://ca.app.clio.com/nc#/bills?type=%7B%22value%22:%22%22%7D&state=%7B%22value%22:%22active%22%7D"
        )
        page.wait_for_load_state("networkidle")

        # 2. Target the exact input box on the right that says "Search by ID"
        search_input = page.locator('input[placeholder="Search by ID"]')
        search_input.wait_for(state="visible", timeout=10000)
        search_input.click()

        # Clear out any previous numbers and filter the table
        page.keyboard.press("Control+A")
        search_input.fill(str(bill_number))
        page.keyboard.press("Enter")

        # Allow the table a moment to filter down rows dynamically
        time.sleep(1.5)

        # 3. Isolate the target row by its explicit ID to avoid misclicks
        target_row = page.get_by_role("row").filter(has_text=str(bill_number)).first
        target_row.wait_for(state="visible", timeout=5000)

        # Click the primary 'Edit' split-button option
        target_row.get_by_role("button", name="Edit", exact=True).click()

        # 4. Settle on the auto-save Edit invoice layout screen
        page.wait_for_load_state("networkidle")
        time.sleep(2.0)

        # 5. Segmented update loop for 'Issue date' masked fields
        print("  [UI] Overwriting Issue Date segments...")
        issue_input = page.locator(
            'input[aria-label="Issue date"], input[name*="issue"]'
        ).first
        issue_input.wait_for(state="visible", timeout=5000)

        # Click on the far-right white space (150 pixels from the left edge) to highlight the Year segment
        issue_input.click(position={"x": 150, "y": 15})
        time.sleep(0.2)

        # Overwrite Year -> Pause -> Tab -> Overwrite Month -> Pause -> Overwrite Day
        page.keyboard.type(TARGET_YEAR, delay=100)
        time.sleep(0.5)  # Pause after Year
        page.keyboard.press("Tab")
        time.sleep(0.1)

        page.keyboard.type(TARGET_MONTH, delay=100)
        time.sleep(0.5)  # Pause after Month
        time.sleep(0.1)

        page.keyboard.type(TARGET_DAY, delay=100)
        page.keyboard.press("Tab")

        time.sleep(0.8)

        # 6. Segmented update loop for 'Due date' masked fields
        print("  [UI] Overwriting Due Date segments...")
        due_input = page.locator(
            'input[aria-label="Due date"], input[name*="due"]'
        ).first

        # Click on the far-right white space (150 pixels from the left edge) to highlight the Year segment
        due_input.click(position={"x": 150, "y": 15})
        time.sleep(0.2)

        # Overwrite Year -> Pause -> Tab -> Overwrite Month -> Pause -> Overwrite Day
        page.keyboard.type(TARGET_YEAR, delay=100)
        time.sleep(0.5)  # Pause after Year
        page.keyboard.press("Tab")
        time.sleep(0.1)

        page.keyboard.type(TARGET_MONTH, delay=100)
        time.sleep(0.5)  # Pause after Month
        time.sleep(0.1)

        page.keyboard.type(TARGET_DAY, delay=100)
        page.keyboard.press("Tab")

        # Click outside in a safe blank space area to blur out the field and guarantee execution focus changes
        print("  [UI] Clicking outside the date elements...")
        page.locator(
            'label:has-text("Subject"), label:has-text("Invoice note")'
        ).first.click(timeout=3000)
        time.sleep(1.0)

        # 7. CRITICAL: Give Clio's live background network requests time to auto-save
        print(
            "  [AUTO-SAVE] Holding 3.0 seconds for background save to commit successfully..."
        )
        time.sleep(3.0)

        print(f"[FINISHED] Bill {bill_number} dates modified.")
        return True

    except Exception as e:
        print(f"  [FAILED] Skipped Bill {bill_number} due to error: {e}")
        return False


def run_bulk_date_modification(bill_numbers_list: list):
    """Orchestrates the modification sequence over your collection of bills."""
    total = len(bill_numbers_list)
    print(f"Starting execution run for {total} bills...")

    success_count = 0
    failed_numbers = []

    with sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(
            USER_DATA_DIR,
            headless=False,
        )
        page = browser.new_page()

        for index, b_num in enumerate(bill_numbers_list, start=1):
            print(f"\n--- Progress: {index}/{total} ---")

            if search_and_modify_bill_dates(page, str(b_num).strip()):
                success_count += 1
            else:
                failed_numbers.append(b_num)

            time.sleep(1.0)

        browser.close()

    print("\n======================= RUN SUMMARY =======================")
    print(f"Successfully modified: {success_count} / {total} bills.")
    if failed_numbers:
        print(f"Failed Bill IDs for manual checklist: {failed_numbers}")


if __name__ == "__main__":
    # Supply your actual bill tracking ID numbers here to loop through them
    TARGET_BILL_NUMBERS = [
        "33319",
        "33320",
    ]

    run_bulk_date_modification(TARGET_BILL_NUMBERS)
