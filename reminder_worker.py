"""Queue due, one-time chat reminders for the scheduled Azure Container Apps Job."""

from __future__ import annotations

from workflow import WorkflowStore, is_business_hours


def main() -> None:
    if not is_business_hours():
        print("reminder_check_skipped_outside_ist_business_hours=true")
        return
    store = WorkflowStore()
    try:
        queued = store.send_due_reminders()
        print(f"reminders_queued={queued}")
    finally:
        store.close()


if __name__ == "__main__":
    main()
