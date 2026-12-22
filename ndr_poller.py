"""Scheduled open-NDR poller for Azure Container Apps Jobs."""

from __future__ import annotations

import os

from credential_protection import TmsKeyProtector
from integrations import poll_open_ndrs
from rate_limiter import DatabaseSlidingWindowRateLimiter
from tms_client import TmsClient
from workflow import WorkflowStore, is_business_hours


def main() -> None:
    if not is_business_hours():
        print("poll_skipped_outside_ist_business_hours=true")
        return
    api_key = os.environ.get("TMS_API_KEY")
    if not api_key:
        raise RuntimeError("TMS_API_KEY is not configured")
    base_url = os.environ.get(
        "TMS_API_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net"
    )
    store = WorkflowStore()
    try:
        protector = TmsKeyProtector.from_environment()
        client = TmsClient(
            base_url,
            api_key,
            limiter=DatabaseSlidingWindowRateLimiter(store.engine, api_key),
        )
        result = poll_open_ndrs(
            store,
            client,
            tms_key_ciphertext=protector.encrypt(api_key),
        )
        print(
            "pages_read={pages} unique_events={events} conversations_started={started} "
            "next_backfill_page={next_page}".format(
                pages=result.pages_read,
                events=result.unique_events,
                started=result.conversations_started,
                next_page=result.next_backfill_page,
            )
        )
    finally:
        store.close()


if __name__ == "__main__":
    main()
