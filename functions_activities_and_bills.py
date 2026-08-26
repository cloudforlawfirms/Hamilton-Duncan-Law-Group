"""One-off scripts: create test activity, delete bills/activities via API or UI."""

from api import API
import time
from playwright.sync_api import sync_playwright

import os
from dotenv import load_dotenv
from utils import file_to_int_list

load_dotenv()
USER_DATA_DIR = os.getenv("USER_DATA_DIR")

clio = API()


def create_activity():
    users = clio.get_users()
    if not users:
        print("No users returned from API")
        return
    user_id = users[0]["id"]
    results = clio.create_activity(
        matter_id=1762389098,
        user_id=user_id,
        date="2026-02-17",
        type="HardCostEntry",
        activity_description_id=None,
        expense_category_id=None,
        note="Testing",
        nonbillable=False,
        quantity=10,
        price=0,
        discount=0,
        tax=0,
    )
    print(results)


def delete_bills(bill_numbers: list):
    """Resolve bill numbers to ids and delete each bill."""
    print(len(bill_numbers))

    all_bill_ids = []
    for bill_number in bill_numbers:
        data = clio.get_invoice(bill_number)

        for bill in data:
            print(bill["id"], bill["number"], bill["state"])

            clio.delete_bill(bill["id"])
            break


def delete_activities(ids: list):
    """Delete activities by Clio activity id."""
    for id in ids:
        print(id)
        clio.delete_activity(id)


def delete_all_bills():
    """Repeatedly delete draft bills until none remain."""
    states = ["draft", "awaiting_approval", "awaiting_payment", "paid"]
    states = ["draft"]
    for state in states:
        while clio.delete_all_bills(state) != 0:
            continue


def delete_all_activities():
    """Bulk-delete via Clio Activities UI (slow sleeps between batches)."""
    with sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(USER_DATA_DIR, headless=False)
        page = browser.new_page()
        page.goto("https://ca.app.clio.com/nc/#/")
        page.get_by_text("Activities", exact=True).click()
        page.get_by_text("Filters", exact=True).click()
        page.get_by_role("combobox", name="Firm user").fill("All users")
        page.get_by_text("Apply filters", exact=True).click()

        # page.get_by_role("combobox", name="start-date").fill("01/01/2000")

        time.sleep(5)
        for i in range(24):
            page.get_by_role("checkbox").first.check()
            page.get_by_text("Delete", exact=True).click()
            page.get_by_role("checkbox").first.check()
            page.get_by_role("button").filter(has_text="Delete entries").click()
            time.sleep(180)


if __name__ == "__main__":
    # bill = clio.get_invoice(2)
    # print(bill)

    # bill_id = 1
    # items = clio.get_bill_line_items(bill_id)
    # print(f"Found {len(items)} line items")

    # id = clio.extract_invoice()["id"].iloc[0]

    # bill_list = file_to_int_list("Testing/input.txt")
    # delete_bills(bill_list)

    activities_list = file_to_int_list("Testing/input.txt")
    delete_activities(activities_list)
