"""Fetch bank accounts and transactions from Clio API; save CSV."""
import requests
import pandas as pd
import os
from dotenv import load_dotenv

# Load your API credentials (ensure you have your ACCESS_TOKEN)
load_dotenv()

ACCESS_TOKEN = os.getenv("ACCESS_TOKEN")
print(ACCESS_TOKEN)

def get_all_bank_accounts(account_type=None, status="opened"):
    """GET /bank_accounts with optional type and status filters."""
    url = "https://ca.app.clio.com/api/v4/bank_accounts"
    headers = {
        "Authorization": f"Bearer {ACCESS_TOKEN}",
        "Content-Type": "application/json"
    }

    # Setting up the query parameters based on your documentation
    params = {
        "order": "id(asc)",
        "limit": 200,
        "status": status,
        "fields": "id,name,type,account_number,institution,balance,currency"
    }

    if account_type:
        params["type"] = account_type
    print(f"Fetching {status} bank accounts...")

    response = requests.get(url, headers=headers, params=params)
    all_accounts = response.json()
    return all_accounts

def get_all_bank_transactions(bank_account_id):
    """Paginate GET /bank_transactions for one account."""
    base_url = "https://ca.app.clio.com/api/v4/bank_transactions"
    headers = {
        "Authorization": f"Bearer {ACCESS_TOKEN}",
        "Content-Type": "application/json"
    }

    # Initial parameters as per Clio Cursor Pagination requirements:
    # 1. order must be id(asc)
    # 2. limit can be up to 200
    params = {
        "bank_account_id": bank_account_id,
        "order": "id(asc)",
        "limit": 200,
        "fields": "id,date,amount,type,description,matter{id,display_number}"
    }

    all_transactions = []
    next_page_url = base_url
    page_count = 1

    print(f"Starting extraction for Bank Account ID: {bank_account_id}")

    while next_page_url:
        print(f"Fetching page {page_count}...")

        # In the first request, we use base_url + params.
        # In subsequent requests, the 'next' field provides the full URL with tokens.
        if page_count == 1:
            response = requests.get(next_page_url, headers=headers, params=params)
        else:
            response = requests.get(next_page_url, headers=headers)

        if response.status_code != 200:
            print(f"Error: {response.status_code} - {response.text}")
            break

        res_json = response.json()
        batch_data = res_json.get("data", [])
        print(len(batch_data))
        all_transactions.extend(batch_data)

        # Check for the 'next' URL in the paging metadata
        next_page_url = res_json.get("meta", {}).get("paging", {}).get("next")

        page_count += 1

    return all_transactions


def save_to_csv(transactions, bank_account_id):
    """Write normalized transactions to bank_transactions_account_{id}.csv."""
    if not transactions:
        print("No transactions found.")
        return

    # Convert list of dictionaries to DataFrame
    df = pd.json_normalize(transactions)

    # Clean up column names (json_normalize turns nested keys like matter.id into matter.id)
    # This makes the CSV much cleaner
    filename = f"bank_transactions_account_{bank_account_id}.csv"
    df.to_csv(filename, index=False)
    print(f"Successfully saved {len(df)} transactions to {filename}")


if __name__ == "__main__":
    # Replace with your specific Bank Account ID
    TARGET_BANK_ACCOUNT_ID = 359595

    transaction_data = get_all_bank_transactions(TARGET_BANK_ACCOUNT_ID)
    save_to_csv(transaction_data, TARGET_BANK_ACCOUNT_ID)