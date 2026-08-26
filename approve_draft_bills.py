"""Read an Excel sheet containing draft bills and update their state to 'awaiting_payment' in Clio by looping until queue is empty."""

from datetime import datetime
import os
import time
import pandas as pd
from api import API

clio_api = API()


def safe_update_invoice_with_retry(
    clio_id: int | str,
    inv_num: str,
    issue_date: str,
    due_date: str,
    max_retries: int = 5,
    initial_backoff: float = 2.0,
) -> tuple[bool, str]:
    """Call clio.update_invoice with exponential backoff on 429 Rate Limits or transient errors."""
    backoff = initial_backoff

    for attempt in range(1, max_retries + 1):
        try:
            res = clio_api.update_invoice(
                clio_id, inv_num, issue_date, due_date, "awaiting_payment", 0
            )

            if isinstance(res, dict) and "error" in res:
                err_type = res["error"].get("type", "")
                err_msg = res["error"].get("message", str(res))

                if "RateLimit" in err_type or "429" in str(res):
                    print(
                        f"  ⚠️ Rate limit hit for #{inv_num}. Retrying in {backoff:.1f}s (Attempt {attempt}/{max_retries})..."
                    )
                    time.sleep(backoff)
                    backoff *= 2
                    continue

                return False, err_msg

            return True, "Success"

        except Exception as e:
            err_str = str(e)
            if "429" in err_str or "RateLimit" in err_str or "Too Many Requests" in err_str:
                print(
                    f"  ⚠️ Rate limit hit (Exception) for #{inv_num}. Retrying in {backoff:.1f}s (Attempt {attempt}/{max_retries})..."
                )
                time.sleep(backoff)
                backoff *= 2
                continue

            return False, err_str.replace("\n", " ")

    return False, f"Failed after {max_retries} retries."


def fetch_top_draft_batch() -> dict:
    """Fetch the top batch (up to 200) of active draft bills from Clio API."""
    all_drafts = {}
    try:
        drafts = clio_api.extract_invoice("draft", None, None, None, None)
        if isinstance(drafts, list):
            for inv in drafts:
                num = str(inv.get("number", "")).strip()
                inv_id = inv.get("id")
                if num and inv_id:
                    all_drafts[num] = inv_id
    except Exception as e:
        print(f"❌ Error fetching draft batch: {e}")

    return all_drafts


def approve_bills_from_excel_loop(
    file_path: str, sheet_name: str | int = 0, batch_delay: float = 0.15
):
    """Loop through Excel file and continuously process batches of 200 draft bills until complete."""
    if not os.path.exists(file_path):
        print(f"❌ Error: File not found at '{file_path}'")
        return

    print(f"Reading Excel file: {file_path}...")
    df = pd.read_excel(file_path, sheet_name=sheet_name)
    df.columns = df.columns.astype(str).str.strip()

    def get_col_value(row, possible_names):
        for name in possible_names:
            for col in row.index:
                if col.lower() == name.lower():
                    return row[col]
        return ""

    processed_rows = []
    today_str = datetime.today().strftime("%Y-%m-%d")

    for idx, row in df.iterrows():
        inv_num = str(
            get_col_value(row, ["Invoice ID", "Invoice Number", "Invoice", "Bill Number"])
        ).strip()

        issue_date = get_col_value(row, ["Issue Date", "Issued Date", "Bill Date", "Date"])
        due_date = get_col_value(row, ["Due Date", "Due_Date"])

        try:
            issue_date = pd.to_datetime(issue_date, errors="coerce").strftime("%Y-%m-%d")
            if issue_date == "NaT" or not issue_date:
                issue_date = today_str
        except Exception:
            issue_date = today_str

        try:
            due_date = pd.to_datetime(due_date, errors="coerce").strftime("%Y-%m-%d")
            if due_date == "NaT" or not due_date:
                due_date = issue_date
        except Exception:
            due_date = issue_date

        if inv_num and inv_num.lower() not in ("nan", "none", ""):
            processed_rows.append(
                {
                    "invoice_number": inv_num,
                    "issue_date": issue_date,
                    "due_date": due_date,
                }
            )

    total_bills = len(processed_rows)
    print(f"Loaded {total_bills} total target bill(s) from Excel file.\n")

    # Store remaining items to process (use dict for fast lookups & removals)
    remaining_targets = {item["invoice_number"]: item for item in processed_rows}

    total_successful = 0
    failed = []
    loop_pass = 1

    # Continuous loop: keeps running until all items in remaining_targets are processed
    while remaining_targets:
        print(f"--- Starting Processing Pass #{loop_pass} (Remaining: {len(remaining_targets)}) ---")

        clio_id_map = fetch_top_draft_batch()

        if not clio_id_map:
            print("❌ No more draft bills returned from Clio API. Stopping loop.")
            break

        # Check how many items in this batch of 200 match our target list
        matching_in_batch = {
            inv_num: clio_id
            for inv_num, clio_id in clio_id_map.items()
            if inv_num in remaining_targets
        }

        if not matching_in_batch:
            print("⚠️ No matching target bills found in current top 200 Clio drafts. Breaking loop.")
            break

        print(f"Found {len(matching_in_batch)} matching draft bill(s) in current batch of 200.\n")

        processed_in_this_pass = 0

        for inv_num, clio_id in matching_in_batch.items():
            item = remaining_targets[inv_num]
            issue_date = item["issue_date"]
            due_date = item["due_date"]

            print(
                f"[{total_successful + 1}/{total_bills}] Updating Invoice #{inv_num} (Clio ID: {clio_id}) | Issue: {issue_date}..."
            )

            success, err_msg = safe_update_invoice_with_retry(
                clio_id, inv_num, issue_date, due_date
            )

            if success:
                total_successful += 1
                processed_in_this_pass += 1
                del remaining_targets[inv_num]  # Remove from target pool
                print(f"  ✔ State updated to 'awaiting_payment'")
            else:
                print(f"  ❌ Failed Invoice #{inv_num}: {err_msg}")
                failed.append({"number": inv_num, "error": err_msg})
                del remaining_targets[inv_num]

            time.sleep(batch_delay)

        print(f"✔ Completed Pass #{loop_pass}: Approved {processed_in_this_pass} bills.\n")
        loop_pass += 1
        time.sleep(1)  # Brief delay between batch cycles

    # Collect any items that were never seen in Clio's draft queue
    for inv_num, item in remaining_targets.items():
        failed.append({"number": inv_num, "error": "Not found in Clio draft state during any pass"})

    print("\n==========================================")
    print(f" Total File Target: {total_bills}")
    print(f" Successfully Updated: {total_successful}")
    print(f" Failed / Skipped   : {len(failed)}")
    print(f"==========================================")

    if failed:
        os.makedirs("Files", exist_ok=True)
        with open("Files/failed_draft_approvals.txt", "w", encoding="utf-8") as f:
            for item in failed:
                f.write(f"Invoice #{item['number']} | Error: {item['error']}\n")
        print("Error log saved to: Files/failed_draft_approvals.txt")


if __name__ == "__main__":
    file_path = r"C:\Users\Owner\Documents\Hamilton\Files\draft bills.xlsx"
    sheet_name = "draft bills"
    approve_bills_from_excel_loop(file_path, sheet_name)