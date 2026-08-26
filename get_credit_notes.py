"""Export credit memos from Clio API to CSV."""
import requests
import pandas as pd
import os
from dotenv import load_dotenv

# Load your API credentials
load_dotenv()
ACCESS_TOKEN = os.getenv("ACCESS_TOKEN")


def get_all_credit_memos(created_since=None):
    """Paginate GET /credit_memos; optional created_since filter."""
    base_url = "https://ca.app.clio.com/api/v4/credit_memos"
    headers = {
        "Authorization": f"Bearer {ACCESS_TOKEN}",
        "Content-Type": "application/json",
    }

    # Parameters for Cursor Pagination
    # Note: Default order is 'date(asc)', but 'id(asc)' is safest for cursor logic if available.
    # The docs specify date(asc) is default, so we will stick to that.
    params = {
        "limit": 200,
        "fields": "id,date,amount,description,discount,voided_at"
    }

    if created_since:
        params["created_since"] = created_since

    all_memos = []
    next_page_url = base_url
    page_count = 1

    print("Starting Credit Memo extraction...")

    while next_page_url:
        print(f"Fetching page {page_count}...")

        if page_count == 1:
            response = requests.get(next_page_url, headers=headers, params=params)
        else:
            response = requests.get(next_page_url, headers=headers)

        if response.status_code != 200:
            print(f"Error {response.status_code}: {response.text}")
            break

        res_json = response.json()
        batch_data = res_json.get("data", [])
        all_memos.extend(batch_data)

        # Pagination check
        next_page_url = res_json.get("meta", {}).get("paging", {}).get("next")
        page_count += 1

    return all_memos


def save_memos_to_excel(memos):
    """Flatten memos to CSV under Files/."""
    if not memos:
        print("No credit memos found to save.")
        return

    # Use json_normalize to flatten nested 'contact', 'user', and 'allocations'
    df = pd.json_normalize(memos)

    # Clean up column names for readability
    # e.g., 'contact.name' instead of 'contact_name'

    # If there are matter/bill IDs hidden in strings (like '326770.0'), clean them
    for col in df.columns:
        if 'id' in col.lower() or 'number' in col.lower():
            df[col] = df[col].astype(str).str.replace(r'\.0$', '', regex=True)

    filename = "Files/clio_credit_memos_export.csv"

    df.to_csv(filename, index=False)
    print(f"Successfully exported {len(df)} credit memos to {filename}")


if __name__ == "__main__":
    # You can pass a date here if you only want recent memos
    # e.g., memo_data = get_all_credit_memos(created_since="2026-01-01T00:00:00Z")

    memo_data = get_all_credit_memos()
    save_memos_to_excel(memo_data)