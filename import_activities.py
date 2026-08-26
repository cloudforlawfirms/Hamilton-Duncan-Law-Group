"""Create activities via API; helpers for bills import workflow."""

import pandas as pd
from api import API
from maps import users_mapping, activity_category_mapping, expense_category_mapping

clio = API()


def check_for_activities(matter_id, start_date, end_date, status="unbilled"):
    """True if Clio returns any activities for matter in range (default status unbilled)."""
    activities = clio.get_activities(status, matter_id, start_date, end_date)
    return len(activities) > 0


def create_activity(row):
    """POST one activity row to Clio. Returns created activity integer ID, True on success without ID, or None if failed."""
    try:
        raw_user_id = row.get("user_id", None)
        if pd.isna(raw_user_id) or str(raw_user_id).lower() in ("nan", "none", ""):
            user_id = None
        else:
            user_id = int(raw_user_id)

        raw_activity_desc_id = row.get("activity_description_id", None)
        activity_description_id = (
            None
            if pd.isna(raw_activity_desc_id) or str(raw_activity_desc_id).lower() in ("nan", "none", "")
            else raw_activity_desc_id
        )

        raw_expense_cat_id = row.get("expense_category_id", None)
        expense_category_id = (
            None
            if pd.isna(raw_expense_cat_id) or str(raw_expense_cat_id).lower() in ("nan", "none", "")
            else raw_expense_cat_id
        )

        res = clio.create_activity(
            matter_id=row["matter_id"],
            user_id=user_id,
            date=row["date"],
            type=row["type"],
            activity_description_id=activity_description_id,
            expense_category_id=expense_category_id,
            note=row["note"],
            nonbillable=row["nonbillable"],
            quantity=row["quantity"],
            price=row["price"],
            discount=row.get("discount", 0),
            tax=row.get("tax", 0),
        )

        # Extract numeric ID if returned
        if isinstance(res, dict):
            return res.get("data", {}).get("id") or res.get("id")
        elif hasattr(res, "id"):
            return res.id
        elif isinstance(res, int) or (isinstance(res, str) and res.isdigit()):
            return int(res)
        elif res == "Successfully imported":
            # Successfully imported, but API response didn't contain an explicit activity ID
            return True

        return None

    except Exception as e:
        print(f"Failed to create activity row: {e}")
        return None


def import_activities(data, bill_number, sheet_name):
    """Import activity rows for one bill.

    Returns:
        tuple: (created_activity_ids: list, success_count: int, fail_count: int)
    """
    data = data.copy()

    created_ids = []
    success = 0
    fail = 0

    for _, row in data.iterrows():
        act_res = create_activity(row)
        if act_res is not None and act_res is not False:
            success += 1
            # Only track numeric IDs for cleanup/rollback
            if isinstance(act_res, int):
                created_ids.append(act_res)
        else:
            fail += 1

    print(
        f"Imported {success} activities out of {success + fail} for bill {bill_number}"
    )
    if fail > 0:
        with open(f"Files/failed_invoices_{sheet_name}.txt", "a", encoding="utf-8") as f:
            f.write(
                f"{bill_number} - Failed to import {fail}/{success + fail} activities\n"
            )

    return created_ids, success, fail


def delete_imported_activities(activity_ids):
    """Roll back/delete created activities by ID if bill generation fails."""
    if not activity_ids:
        return

    valid_ids = [act_id for act_id in activity_ids if isinstance(act_id, int)]

    if not valid_ids:
        return

    print(f"\n  [ROLLBACK] Deleting {len(valid_ids)} orphaned activities from Clio...")
    for act_id in valid_ids:
        try:
            clio.delete_activity(act_id)
            print(f"    ✔ Deleted activity ID {act_id}")
        except Exception as e:
            print(f"    ❌ Failed to delete activity ID {act_id}: {e}")