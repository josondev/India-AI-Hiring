"""Queue due, one-time chat reminders for the scheduled Azure Container Apps Job."""

from __future__ import annotations

from workflow import WorkflowStore


def main() -> None:
    store = WorkflowStore()
    try:
        queued = store.send_due_reminders()
        print(f"reminders_queued={queued}")
    finally:
        store.close()


if __name__ == "__main__":
    main()
