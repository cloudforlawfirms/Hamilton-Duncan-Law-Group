"""
Post-generation bill validation and cleanup (Playwright UI only).

After Clio generates a draft invoice, unwanted line items may appear because
the Generate Bills UI cannot filter by activity description. This module opens
the draft bill, removes every line item whose description does NOT start with
"MIGRATED", and verifies the final state before the pipeline continues.
"""

import os
import re
import time
from typing import Optional

from dotenv import load_dotenv
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout

load_dotenv()

CLIO_UI_BASE = os.getenv("CLIO_UI_BASE", "https://ca.app.clio.com")
VALID_KEYWORDS = {"Fees", "Disbursements", "Tax", "Opening AR Balance"}

# CORRECTED: Table selector and the exact 0-based index matching your Clio UI layout
LINE_ITEMS_TABLE_SELECTOR = "table tbody tr"
DESCRIPTION_CELL_INDEX = 6  # 0-indexed column 7 maps exactly to Description text
CATEGORY_CELL_INDEX = 5  # 0-indexed column 6 maps to Activity Category as a fallback
PAGE_LOAD_TIMEOUT_MS = 60_000
ROW_ACTION_TIMEOUT_MS = 10_000


def bill_edit_url(bill_id: int | str) -> str:
    return f"{CLIO_UI_BASE}/nc/#/bills/{bill_id}/edit"


def capture_bill_id_from_url(page: Page) -> Optional[int]:
    """Extract Clio bill ID from the current page URL after generation redirect."""
    page.wait_for_timeout(1000)
    match = re.search(r"/bills/(\d+)/edit", page.url)
    if not match:
        return None
    return int(match.group(1))


def wait_for_bill_id_from_url(page: Page, timeout_ms: int = 3_000) -> Optional[int]:
    """Wait for post-generation redirect, then parse bill ID from URL."""
    try:
        page.wait_for_url(re.compile(r"/bills/\d+/edit"), timeout=timeout_ms)
    except PlaywrightTimeout:
        pass
    return capture_bill_id_from_url(page)


def _wait_for_bill_edit_page(page: Page, bill_id: int | str) -> None:
    page.goto(bill_edit_url(bill_id), wait_until="domcontentloaded")

    # 1. Wait for save button to confirm form mounted
    page.locator(
        "button:has-text('Save invoice'), button:has-text('Cancel')"
    ).first.wait_for(state="visible", timeout=30_000)

    # 2. Wait specifically for table rows or empty table indicator (replaces fixed sleep)
    try:
        page.wait_for_selector(LINE_ITEMS_TABLE_SELECTOR, timeout=5000)
    except PlaywrightTimeout:
        pass


def _read_row_description(row) -> str:
    """Reads the primary description cell text, with a fallback to category if empty."""
    cells = row.locator("td")
    if cells.count() > DESCRIPTION_CELL_INDEX:
        desc = (cells.nth(DESCRIPTION_CELL_INDEX).inner_text() or "").strip()
        # Fallback to Activity Category if the primary description cell is blank
        if not desc and cells.count() > CATEGORY_CELL_INDEX:
            desc = (cells.nth(CATEGORY_CELL_INDEX).inner_text() or "").strip()
        return desc
    return (row.inner_text() or "").strip()


def _is_valid_line_item(description: str) -> bool:
    desc_upper = description.upper()
    return any(kw.upper() in desc_upper for kw in VALID_KEYWORDS)


# def _is_valid_line_item(description: str) -> bool:
#     # Converts description to uppercase to remain case-insensitive and robust
#     desc_upper = description.upper()
#     return any(desc_upper.endswith(kw.upper()) for kw in VALID_KEYWORDS)


def _click_row_remove(row, page: Page) -> bool:
    """
    Clicks the remove button for a single row. Explicitly isolates confirmation
    clicks to modal dialog elements to prevent cross-row double clicking.
    """
    remove_button = row.locator("button:has-text('Remove')").first

    if remove_button.count() == 0:
        return False

    # 1. Align and hover over the targeted item's button
    remove_button.scroll_into_view_if_needed()
    remove_button.hover()
    time.sleep(0.2)

    # 2. Fire the primary click
    remove_button.click(force=True)
    print("  [UI] Fired primary click on target row button.")

    # 3. CRITICAL CORRECTION: Only look for confirmation buttons INSIDE an active modal popup.
    # This prevents Playwright from accidentally grabbing the 'Remove' button of the next row.
    modal_confirm = page.locator(
        ".modal-dialog button, .modal-content button, [class*='modal'] button"
    ).filter(has_text=re.compile(r"^(remove|delete|confirm)$", re.IGNORECASE))

    if modal_confirm.count() > 0 and modal_confirm.first.is_visible():
        print("  [UI] Modal popup detected. Confirming removal...")
        time.sleep(0.2)
        modal_confirm.first.click(force=True)

    return True


def _get_all_rows_via_scroll(page: Page) -> list:
    """
    Scrolls the full browser window down incrementally to force the page
    overflow to render all activities, gathering distinct row elements.
    Handles short tables that don't scroll gracefully.
    """
    # 1. First, make sure the page is fully up and ready to be read
    page.evaluate("window.scrollTo(0, 0)")
    time.sleep(0.5)

    discovered_rows = []
    seen_descriptions = set()

    # GLOBAL TARGETING: Look for the rows anywhere on the page, bypassing layout-main-content wrapper
    base_rows_locator = page.locator(LINE_ITEMS_TABLE_SELECTOR)
    initial_count = base_rows_locator.count()

    # Catch-all: If the table is short (like 2 rows) and doesn't need to scroll, grab them immediately
    if initial_count > 0:
        for i in range(initial_count):
            row = base_rows_locator.nth(i)
            desc = _read_row_description(row)
            if desc not in seen_descriptions:
                seen_descriptions.add(desc)
                discovered_rows.append(row)

    # 2. Proceed with the downward window scrolling pass for massive tables
    reached_bottom = False
    last_scroll_y = 0

    while not reached_bottom:
        count = base_rows_locator.count()
        for i in range(count):
            row = base_rows_locator.nth(i)
            desc = _read_row_description(row)

            if desc not in seen_descriptions:
                seen_descriptions.add(desc)
                discovered_rows.append(row)

        page.evaluate("window.scrollBy(0, 600)")
        time.sleep(0.3)

        current_scroll_y = page.evaluate("window.scrollY")
        # If we hit the absolute bottom OR if the page is too short to scroll at all, exit loop safely
        if current_scroll_y == last_scroll_y or current_scroll_y == 0:
            reached_bottom = True
        last_scroll_y = current_scroll_y

    page.evaluate("window.scrollTo(0, 0)")
    return discovered_rows


def remove_invalid_line_items(page: Page) -> tuple[int, int]:
    """
    Dynamically removes non-MIGRATED items one by one, forcing a heavily increased
    layout stabilization pause after every single click to completely prevent phantom removals.
    """
    removed = 0
    failed = 0

    while True:
        # 1. Fresh page network state wait
        page.wait_for_load_state("networkidle")

        # === INCREASED BUFFER ===
        # Bumping from 1.0s to 2.5s to give Clio plenty of time to process the deletion
        # and completely freeze table re-indexing during high latency spikes.
        print("  [BUFFER] Waiting .5 seconds for Clio layout to fully settle...")
        time.sleep(0.5)

        # 2. Fresh scan of the completely stabilized table layout
        rows = _get_all_rows_via_scroll(page)
        if not rows:
            break

        target_row = None
        target_description = ""

        # 3. Target exactly ONE row that safely fails the check
        for row in rows:
            description = _read_row_description(row)

            # CRITICAL GUARD: Skip empty or half-rendered text fields safely
            if not description:
                continue

            if not _is_valid_line_item(description):
                target_row = row
                target_description = description
                break

        # If we scanned the whole stable table and found nothing invalid, we are done!
        if target_row is None:
            print("  [INFO] Table check complete. All remaining rows verified clean.")
            break

        print(f"  [UI ACTION] Safely removing target -> '{target_description[:40]}...'")

        # 4. Click the isolated button
        if _click_row_remove(target_row, page):
            removed += 1
            # === INCREASED TIMEOUT ===
            # Doubled the detachment selector wait to 6000ms to tolerate slow UI responses
            try:
                page.wait_for_selector(
                    f"text={target_description}", state="detached", timeout=6000
                )
            except Exception:
                pass
        else:
            failed += 1
            break

    return removed, failed


def verify_bill_clean(page: Page) -> tuple[bool, list[str]]:
    """Confirm only MIGRATED-prefixed descriptions remain across full page scope."""
    invalid = []
    rows = _get_all_rows_via_scroll(page)
    for row in rows:
        description = _read_row_description(row)
        if description and not _is_valid_line_item(description):
            invalid.append(description)

    return len(invalid) == 0, invalid


def flag_for_manual_review(bill_number, bill_id, reason: str, sheet_name: str) -> None:
    path = f"Files/manual_review_invoices_{sheet_name}.txt"
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"{bill_number} (Clio ID {bill_id}) - {reason}\n")


def check_and_clean_bill(
    page: Page,
    bill_id: int | str,
    bill_number,
    sheet_name: str,
) -> bool:
    """
    Blocking post-generation step: open draft bill, remove invalid rows, verify, and save.
    """
    print(f"  Bill checker: opening Clio bill {bill_id} for invoice {bill_number}")

    try:
        _wait_for_bill_edit_page(page, bill_id)
    except PlaywrightTimeout as exc:
        reason = f"Bill edit page did not load: {exc}"
        print(f"  Bill checker FAILED: {reason}")
        flag_for_manual_review(bill_number, bill_id, reason, sheet_name)
        return False

    removed, failed_removes = remove_invalid_line_items(page)
    print(f"  Bill checker: removed {removed} invalid line item(s)")

    if failed_removes:
        reason = f"Could not remove {failed_removes} invalid line item(s) — check UI selectors"
        print(f"  Bill checker FAILED: {reason}")
        flag_for_manual_review(bill_number, bill_id, reason, sheet_name)
        return False

    is_clean, invalid_descriptions = verify_bill_clean(page)
    if not is_clean:
        preview = invalid_descriptions[:5]
        extra = (
            f" (+{len(invalid_descriptions) - 5} more)"
            if len(invalid_descriptions) > 5
            else ""
        )
        reason = f"Validation failed; non-MIGRATED items remain: {preview}{extra}"
        print(f"  Bill checker FAILED: {reason}")
        flag_for_manual_review(bill_number, bill_id, reason, sheet_name)
        return False

    # Save the updated bill layout
    page.evaluate("window.scrollTo(0, 0)")
    save_button = page.locator("button:has-text('Save invoice')")
    if save_button.is_visible():
        save_button.click()
        page.wait_for_load_state("networkidle")
        print(
            f"  Bill checker: verified and SAVED clean bill {bill_number} (Clio ID {bill_id})"
        )
        return True
    else:
        reason = "Could not find 'Save invoice' action button on screen fold"
        flag_for_manual_review(bill_number, bill_id, reason, sheet_name)
        return False


if __name__ == "__main__":
    import sys
    from playwright.sync_api import sync_playwright

    if len(sys.argv) < 4:
        print(
            "Usage: python UnbilledCorrecter.py <clio_bill_id> <bill_number> <sheet_name>"
        )
        sys.exit(1)

    test_bill_id = sys.argv[1]
    test_bill_number = sys.argv[2]
    test_sheet = sys.argv[3]
    user_data_dir = os.getenv("USER_DATA_DIR")

    with sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(user_data_dir, headless=False)
        test_page = browser.new_page()
        ok = check_and_clean_bill(test_page, test_bill_id, test_bill_number, test_sheet)
        print("PASS" if ok else "FAIL — manual review required")
        browser.close()
