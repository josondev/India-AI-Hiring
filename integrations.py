"""Bounded ingestion of open NDR pages from the Dellivery TMS."""

from __future__ import annotations

from dataclasses import dataclass

from schema import NdrEvent
from tms_client import TmsClient
from workflow import ConversationAgent, WorkflowStore


@dataclass(frozen=True)
class NdrPollResult:
    pages_read: int
    unique_events: int
    conversations_started: int
    next_backfill_page: int


def poll_open_ndrs(
    store: WorkflowStore,
    client: TmsClient,
    *,
    tms_key_ciphertext: str,
    per_page: int = 50,
) -> NdrPollResult:
    if not 1 <= per_page <= 50:
        raise ValueError("per_page must be between 1 and 50")

    latest = client.list_ndrs(status="open", page=1, per_page=per_page)
    pages = [latest]
    next_backfill_page = 2
    if latest.next_page is not None:
        backfill_page = store.get_ndr_backfill_page()
        backfill = client.list_ndrs(
            status="open",
            page=backfill_page,
            per_page=per_page,
        )
        pages.append(backfill)
        next_backfill_page = backfill.next_page or 2
    store.set_ndr_backfill_page(next_backfill_page)

    events: dict[str, NdrEvent] = {}
    for page in pages:
        for ndr in page.data:
            events.setdefault(ndr.ndr_id, ndr)

    agent = ConversationAgent(store, client)
    started = 0
    for ndr in events.values():
        turn = agent.start(ndr, tms_key_ciphertext=tms_key_ciphertext)
        started += bool(turn.messages)

    return NdrPollResult(
        pages_read=len(pages),
        unique_events=len(events),
        conversations_started=started,
        next_backfill_page=next_backfill_page,
    )
