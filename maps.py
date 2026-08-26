"""CSV-driven lookups: matter/custom number, client name, category maps (lazy)."""
from api import API
import pandas as pd

clio = API()

# Matter number to matter id
matter_data = pd.read_csv("Files/matters.csv", encoding="utf-8-sig")
matter_data.columns = matter_data.columns.str.strip()
matter_data = matter_data[["Unique ID", "Custom Number"]]
matter_map = {}
for index, row in matter_data.iterrows():
    matter_map[str(row["Custom Number"])] = int(row["Unique ID"])

# Client name to client id
client_data = pd.read_csv("Files/clients.csv", usecols=["ID", "Contact Name"])
client_map = {}
for index, row in client_data.iterrows():
    client_map[str(row["Contact Name"])] = int(row["ID"])


def get_activity_category_mapping():
    """Name -> activity_description id from Clio."""
    activity_categories_df = clio.activity_categories()
    mapping = dict(zip(activity_categories_df['activity_name'], activity_categories_df['activity_id']))
    return mapping

def get_expense_category_mapping():
    """Name -> expense_category id from Clio."""
    expense_categories_df = clio.expense_categories()
    mapping = dict(zip(expense_categories_df['expense_name'], expense_categories_df['expense_id']))
    return mapping

def get_users_mapping():
    """Display name -> user id from Clio."""
    users = clio.get_users()
    mapping = {user["name"]: user["id"] for user in users}
    return mapping

def get_currencies_mapping():
    """Display name -> currency id from Clio."""
    currencies = clio.get_currencies()
    mapping = {c["code"]: c["id"] for c in currencies}
    return mapping

activity_category_mapping = {}
expense_category_mapping = {}
users_mapping = get_users_mapping()
currencies_mapping = get_currencies_mapping()

if __name__ == "__main__":
    print(currencies_mapping)

    # print(matter_map.get("3002730.0"))
    # print(client_map.get("1000428884 Ontario Inc"))

    # for activity, id in activity_category_mapping.items():
    #     print(f"{activity}")
    # print("---")
    # for expense, id in expense_category_mapping.items():
    #     print(f"{expense}")

