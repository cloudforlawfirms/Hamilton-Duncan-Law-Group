"""Create time/expense categories in Clio from an Excel template."""
import pandas as pd
from api import API


def create_expense_category(entry_type, name, rate):
    """Wrapper for API create_expense_category."""
    clio = API()
    result = clio.create_expense_category(entry_type, name, rate)
    print(result)

def create_time_category(name, rate):
    """Wrapper for API create_time_category."""
    clio = API()
    result = clio.create_time_category(name, rate)
    print(result)

def import_categories(file_path, sheet_name):
    """Read rows and create each category (skips index 1)."""
    df = pd.read_excel(file_path, sheet_name=sheet_name)
    print(f"Importing {len(df)} categories")
    for index, row in df.iterrows():
        if index == 1:
            continue
        name = row["Name"]
        rate = row["Rate"] if not pd.isna(row["Rate"]) else None

        if row["Time/Expense Category"] == "Time Category":
            print(f"{index + 1} of {len(df)}: Creating time category {name}")
            create_time_category(name, rate)
        elif row["Time/Expense Category"] == "Expense Category":
            if row["Expense Type"] == "Hard Cost":
                expense_type = "hard_cost"
            elif row["Expense Type"] == "Soft Cost":
                expense_type = "soft_cost"
            else:
                expense_type = "unassociated"
            print(f"{index + 1} of {len(df)}: Creating expense category {name} with expense type {expense_type}")
            create_expense_category(expense_type, name, rate)
    print(f"Importing completed")


if __name__ == "__main__":
    # import_categories("Files/Activities Categories.xlsx", "Sheet2")
    clio = API()
    print(len(clio.expense_categories()))
    print(len(clio.activity_categories()))


    # df = pd.read_excel("Files/categories (1).xlsx")

    # names = {
    #     row["Name"] for index, row in df.iterrows()
    # }

    # clio.delete_time_categories_by_name(names)