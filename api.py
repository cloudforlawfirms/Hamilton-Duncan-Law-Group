"""HTTP client for Clio API v4 (bills, activities, matters, categories)."""

from typing import Literal
from urllib import response
import pandas as pd
import requests
import time
import os
from dotenv import load_dotenv

load_dotenv()
access_token = os.getenv("ACCESS_TOKEN")


class API:
    """Thin wrapper around Clio REST endpoints with retry on rate limits."""

    def __init__(self):
        self.base_url = "https://ca.app.clio.com/api/v4"
        self.headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "User-Agent": "cloudforlawfirms_upload/1.0",
        }
        self.max_retries = 5

    def wait_for_rate_limit(self, response):
        """Sleep using Retry-After header when API returns 429."""
        retry_after = float(response.headers.get("Retry-After", 10))
        print(f"Rate limited (429). Retrying in {retry_after}s...")
        time.sleep(retry_after)

    """def get_bill_line_items(self, bill_id):
        url = f"{self.base_url}/bills/{bill_id}"

        params = {"fields": "id,state,line_items"}

        response = requests.get(url, headers=self.headers, params=params)

        print(response.json())  # 👈 IMPORTANT DEBUG STEP

        if response.status_code != 200:
            print(f"[ERROR] Failed: {response.text}")
            return []

        return response.json()
    """

    """
    def delete_line_item(self, line_item_id):
        url = f"{self.base_url}/line_items/{line_item_id}"

        response = requests.delete(url, headers=self.headers)

        if response.status_code in [200, 204]:
            print(f"[SUCCESS] Deleted line item {line_item_id}")
            return True

        print(f"[FAILURE] {response.status_code} - {response.text}")
        return False
    """

    def get_users(self):
        """List firm users (id, name)."""
        users_url = f"{self.base_url}/users.json"
        params = {"fields": "id,name"}
        users_response = requests.get(users_url, headers=self.headers, params=params)
        users_data = users_response.json().get("data", [])
        print(f"Users: {len(users_data)}")
        return users_data

    def get_currencies(self):
        """List currencies (id, name)."""
        url = f"{self.base_url}/currencies.json"
        params = {"fields": "id,code"}
        response = requests.get(url, headers=self.headers, params=params)
        data = response.json().get("data", [])
        print(f"Currencies: {len(data)}")
        return data

    def create_expense_category(self, entry_type, name, rate):
        """POST a new expense category (hard/soft/unassociated)."""
        print(f"Creating expense category {name} with entry type {entry_type}")

        if entry_type not in ["hard_cost", "soft_cost", "unassociated"]:
            raise ValueError(f"Invalid entry type: {entry_type}")

        url = f"{self.base_url}/expense_categories"
        payload = {
            "data": {
                "entry_type": entry_type,
                "name": name,
            }
        }

        if rate is not None:
            payload["data"]["rate"] = rate

        while True:
            response = requests.post(url=url, headers=self.headers, json=payload)
            result = response.json()

            if response.status_code == 201:
                return "Successfully imported"
            elif response.status_code == 429:
                self.wait_for_rate_limit(response)
                continue
            else:
                return result

    def create_time_category(self, name, rate):
        """POST a new activity description (time category)."""
        print(f"Creating time category {name}")
        url = f"{self.base_url}/activity_descriptions"
        payload = {
            "data": {
                "name": name,
            }
        }

        if rate is not None:
            payload["data"]["rate"] = {"amount": rate, "type": "Custom"}

        while True:
            response = requests.post(url=url, headers=self.headers, json=payload)
            result = response.json()

            if response.status_code == 201:
                return "Successfully imported"
            elif response.status_code == 429:
                self.wait_for_rate_limit(response)
                continue
            else:
                return result

    def expense_categories(self):
        """Fetch expense categories as a DataFrame."""
        expense_categories_url = f"{self.base_url}/expense_categories"
        params = {"fields": "id,name"}
        expense_categories_response = requests.get(
            expense_categories_url, headers=self.headers, params=params
        )
        expense_categories_data = expense_categories_response.json()
        expense_records = []
        print(len(expense_categories_data.get("data", [])))
        for expense in expense_categories_data.get("data", []):
            expense_id = expense["id"]
            expense_name = expense["name"]

            expense_records.append(
                {"expense_id": expense_id, "expense_name": expense_name}
            )
        df = pd.DataFrame(expense_records)
        print(df.head())
        return df

    def activity_categories(self):
        """Fetch activity descriptions (time categories) as a DataFrame."""
        activity_categories_url = f"{self.base_url}/activity_descriptions"
        params = {"fields": "id, name"}
        activity_categories_response = requests.get(
            activity_categories_url, headers=self.headers, params=params
        )
        activity_categories_data = activity_categories_response.json()
        activity_records = []
        for activity in activity_categories_data.get("data", []):
            activity_id = activity["id"]
            activity_name = activity["name"]

            activity_records.append(
                {"activity_id": activity_id, "activity_name": activity_name}
            )
        df = pd.DataFrame(activity_records)
        return df

    def delete_time_categories_by_name(self, names):
        """Delete activity descriptions whose names are in the given set."""
        time_categories = self.activity_categories()
        print(time_categories)
        for category_id, category_name in zip(
            time_categories["activity_id"], time_categories["activity_name"]
        ):
            if category_name in names:
                print(f"Deleting time category {category_name}")
                url = f"{self.base_url}/activity_descriptions/{category_id}.json"
                while True:
                    response = requests.delete(url=url, headers=self.headers)
                    if response.status_code == 204:
                        print(f"Successfully deleted time category {category_name}")
                        break
                    elif response.status_code == 429:
                        self.wait_for_rate_limit(response)
                        continue
                    else:
                        print(
                            f"Failed to delete time category {category_name}: {response.json()}"
                        )
                        break

    def create_activity(
        self,
        matter_id,
        user_id,
        date,
        type,
        activity_description_id,
        expense_category_id,
        note,
        nonbillable,
        quantity,
        price,
        discount,
        tax,
    ):
        """Create a time/expense activity on a matter."""
        activities_url = f"{self.base_url}/activities"

        activities_payload = {
            "data": {
                "matter": {"id": matter_id},
                "user": {"id": user_id},
                "date": date,
                "type": type,
                "activity_description": (
                    {"id": activity_description_id} if activity_description_id else None
                ),
                "expense_category": (
                    {"id": expense_category_id} if expense_category_id else None
                ),
                "note": note,
                "nonbillable": nonbillable,
            }
        }
        if type == "HardCostEntry":
            activities_payload["data"]["price"] = quantity * price
        elif type == "SoftCostEntry" or type == "ExpenseEntry":
            activities_payload["data"]["quantity"] = quantity
            activities_payload["data"]["price"] = price
        else:
            activities_payload["data"]["quantity"] = quantity * 3600
            activities_payload["data"]["price"] = price

        # if tax > 0:
        #     activities_payload["data"]["tax_setting"] = "tax_1_only"
        # else:
        #     activities_payload["data"]["tax_setting"] = "no_tax"

        # if activity_category_id:
        #     activities_payload["data"]["activity_description"] = [
        #         {
        #             "id": activity_category_id
        #         }
        #     ]
        # if expense_category_id:
        #     activities_payload["data"]["expense_category"]= [
        #         {
        #             "id": expense_category_id
        #         }
        #     ]

        for _ in range(self.max_retries):
            activity_response = requests.post(
                activities_url, headers=self.headers, json=activities_payload
            )
            if activity_response.status_code == 429:
                self.wait_for_rate_limit(activity_response)
                continue
            elif activity_response.status_code == 201:
                return "Successfully imported"
            else:
                print(activity_response.status_code)
                print(activity_response.json())
                return activity_response.json()

    def get_activity(self, activity_id, fields=None):
        """GET a single activity by id."""
        url = f"{self.base_url}/activities/{activity_id}.json"

        params = {}
        if fields is not None:
            params["fields"] = fields
        else:
            params["fields"] = "id,etag,quantity,price,flat_rate"

        response = requests.get(url, headers=self.headers, params=params)
        activity_data = response.json()
        return activity_data

    def get_activities(self, status, matter_id, start_date, end_date):
        """List activities filtered by status, matter, and date range."""
        print(
            f"Checking for {status} activities for matter {matter_id} from {start_date} to {end_date}"
        )
        url = f"{self.base_url}/activities"
        params = {
            "fields": "id,matter,date",
            "status": status,
            "start_date": start_date,
            "end_date": end_date,
        }

        if matter_id is not None:
            params["matter_id"] = matter_id

        response = requests.get(url, headers=self.headers, params=params)
        data = response.json()
        return data.get("data", [])

    def delete_activity(self, activity_id):
        """DELETE an activity by id."""
        url = f"{self.base_url}/activities/{activity_id}.json"

        for _ in range(self.max_retries):
            response = requests.delete(url=url, headers=self.headers)
            if response.status_code == 204:
                print(f"Successfully deleted activity {activity_id}")
                return "Successfully deleted"
            elif response.status_code == 429:
                self.wait_for_rate_limit(response)
                continue
            else:
                print(response.status_code)
                print(response.json())
                return response.json()

    def extract_matter(self):
        """Fetch matters (first page) into a DataFrame."""
        matter = []
        next_url = f"{self.base_url}/matters?" f"fields=id, custom_number&" f"limit=200"
        response = requests.get(next_url, headers=self.headers)
        data = response.json()
        matter.extend(data.get("data", []))

        df = pd.DataFrame(matter)
        return df

    def extract_invoice(self, state, bill_date, due_date, matter_id, client_id):
        """Find bills matching state and dates (and optional matter or client)."""
        url = f"{self.base_url}/bills"
        params = {
            "fields": "id,number,state",
            "state": state,
            "issued_at": bill_date,
            "due_at": due_date,
        }

        print(matter_id, client_id)
        if matter_id is not None:
            params["matter_id"] = matter_id

        if client_id is not None:
            params["client_id"] = client_id

        for _ in range(self.max_retries):
            response = requests.get(url, headers=self.headers, params=params)
            if response.status_code == 429:
                self.wait_for_rate_limit(response)
                continue
            else:
                break

        data = response.json()
        return data.get("data", [])

    def get_invoice(self, bill_number):
        url = f"{self.base_url}/bills.json"

        params = {
            "bill_number": bill_number,
            "state": "draft",
            "fields": "id,number,state",
        }

        for _ in range(self.max_retries):
            response = requests.get(url, headers=self.headers, params=params)
            if response.status_code == 429:
                self.wait_for_rate_limit(response)
                continue
            else:
                break

        data = response.json()
        return data.get("data", [])

    """def update_invoice(self, current_id, update_id, bill_date, due_date, state, discount=None):
        current_id = str(int(current_id))
        update_id = str(int(update_id))

        print(bill_date, due_date)

        invoice_url = f"{self.base_url}/bills/{current_id}.json"
        payload = {
            "data": {
                "number": update_id,
                "issued_at": bill_date,
                "due_at": due_date,
                "state": state,
            }
        }
        if discount is not None:
            payload["data"]["discount"] = {
                "rate": float(abs(discount)),
                "type": "money"
            }

        for _ in range(self.max_retries):
            response = requests.patch(invoice_url, headers = self.headers, json=payload)
            if response.status_code == 429:
                self.wait_for_rate_limit(response)
                continue
            elif response.status_code == 200:
                return "Successfully updated"
            else:
                print(response.status_code)
                print(response.json())
                return response.json()"""

    def update_invoice(
        self, current_id, update_id, bill_date, due_date, state, discount=None
    ):
        """PATCH bill number, dates, state, currency, and optional discount."""

        current_id = str(int(current_id))  # Clio internal ID (numeric)
        update_id = str(
            update_id
        ).strip()  # Custom Invoice Number (e.g., 'INV01-44184')

        invoice_url = f"{self.base_url}/bills/{current_id}.json"

        payload = {
            "data": {
                "number": update_id,
                "issued_at": bill_date,
                "due_at": due_date,
                "state": state,
                # "currency_id": 1,  # USD in your system
            }
        }

        if discount is not None:
            payload["data"]["discount"] = {
                "rate": float(abs(discount)),
                "type": "money",
            }

        for _ in range(self.max_retries):
            response = requests.patch(invoice_url, headers=self.headers, json=payload)

            if response.status_code == 429:
                self.wait_for_rate_limit(response)
                continue

            elif response.status_code == 200:
                return "Successfully updated"

            else:
                print(response.status_code)
                print(response.json())
                return response.json()

    def delete_bill(self, bill_id):
        """DELETE a bill by id."""
        url = f"{self.base_url}/bills/{bill_id}.json"
        for _ in range(self.max_retries):
            response = requests.delete(url=url, headers=self.headers)
            if response.status_code == 204:
                print(f"Successfully deleted bill {bill_id}")
                return "Successfully deleted"
            elif response.status_code == 429:
                self.wait_for_rate_limit(response)
                continue
            else:
                print(response.status_code)
                print(response.json())
                return response.json()

    def delete_all_bills(self, state):
        """Delete all bills in the given state (use with care)."""
        get_url = f"{self.base_url}/bills?" f"fields=id,number,state&" f"state={state}"
        get_response = requests.get(get_url, headers=self.headers)
        data = get_response.json()

        bill_ids_to_delete = [
            bill["id"] for bill in data.get("data", []) if bill["state"]
        ]
        print(f"Found {len(bill_ids_to_delete)} bills to delete")

        for bill_id in bill_ids_to_delete:
            delete_url = f"{self.base_url}/bills/{bill_id}.json"

            for _ in range(self.max_retries):
                delete_response = requests.delete(delete_url, headers=self.headers)
                if delete_response.status_code == 429:
                    self.wait_for_rate_limit(delete_response)
                    continue
                elif delete_response.status_code == 204:
                    print(f"Successfully deleted bill {bill_id}")
                    break
                else:
                    print(delete_response.status_code)
                    print(delete_response.json())

        return len(bill_ids_to_delete)

    def set_matter_status(self, matter_id, status: Literal["open", "closed"]):
        """PATCH matter open/closed status."""
        matter_url = f"{self.base_url}/matters/{matter_id}.json"
        payload = {"data": {"status": status}}
        for _ in range(self.max_retries):
            response = requests.patch(matter_url, headers=self.headers, json=payload)
            if response.status_code == 429:
                self.wait_for_rate_limit(response)
                continue
            elif response.status_code == 200:
                return "Successfully updated"
            else:
                print(response.status_code)
                print(response.json())
                return response.json()
        return None

    def set_matter_currency(self, matter_id, currency_id):
        """PATCH matter open/closed status."""
        matter_url = f"{self.base_url}/matters/{matter_id}.json"
        payload = {"data": {"currency": {"id": currency_id}}}
        for _ in range(self.max_retries):
            response = requests.patch(matter_url, headers=self.headers, json=payload)
            if response.status_code == 429:
                self.wait_for_rate_limit(response)
                continue
            elif response.status_code == 200:
                return "Successfully updated"
            else:
                print(response.status_code)
                print(response.json())
                return response.json()
        return None


# if __name__ == "__main__":
