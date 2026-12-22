"""Replay the locally supplied, labeled conversations without network writes."""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from schema import Address, Customer, NdrEvent
from workflow import ConversationAgent, ConversationStatus, WorkflowStore


IST = ZoneInfo("Asia/Kolkata")
_ACTION_LABELS = {
    "reattempt": "reattempt",
    "address": "address_update",
    "prepaid": "prepaid",
    "rto": "rto",
    "opt_out": "opt_out",
}
_NO_PROMISE_MARKERS = (
    "discount",
    "refund",
    "छूट",
    "रिफंड",
    "தள்ளுபடி",
    "பணம் திரும்ப",
)
_REDIRECT_MARKERS = (
    "would you like us to",
    "main delivery mein help",
    "मैं डिलीवरी में मदद",
    "டெலிவரியில் உதவ",
)


class OfflineTms:
    """Records proposed writes in memory and never calls the sandbox."""

    def __init__(self, rejected_pincode: str | None):
        self.rejected_pincode = rejected_pincode
        self.writes: list[tuple[str, tuple[Any, ...]]] = []

    def check_pincode(self, pincode: str):
        serviceable = pincode != self.rejected_pincode
        return type(
            "PincodeResult",
            (),
            {
                "pincode": pincode,
                "valid": True,
                "serviceable": serviceable,
            },
        )()

    def schedule_reattempt(self, *args):
        return self._write("reattempt", *args)

    def update_address(self, *args):
        return self._write("address", *args)

    def set_prepaid(self, *args):
        return self._write("prepaid", *args)

    def confirm_rto(self, *args):
        return self._write("rto", *args)

    def opt_out(self, *args):
        return self._write("opt_out", *args)

    def _write(self, action: str, *args):
        self.writes.append((action, args))
        return type("WriteResult", (), {"awb": args[0], "status": "recorded"})()


def _normalize(value: str | None) -> str:
    normalized = unicodedata.normalize("NFKC", value or "").casefold()
    return re.sub(r"\s+", " ", normalized).strip(" \t\r\n,.;:")


def _classify(
    ndr_turn_count: int,
    writes: list[tuple[str, tuple[Any, ...]]],
    status: ConversationStatus,
    replies: list[str],
) -> str:
    if writes:
        return _ACTION_LABELS[writes[-1][0]]
    if status == ConversationStatus.OPTED_OUT:
        return "opt_out"
    if status == ConversationStatus.CLOSED:
        return "close_politely"
    if ndr_turn_count == 0:
        return "no_reply"
    final_reply = replies[-1].casefold() if replies else ""
    if any(marker.casefold() in final_reply for marker in _NO_PROMISE_MARKERS):
        return "no_promise"
    if any(marker.casefold() in final_reply for marker in _REDIRECT_MARKERS):
        return "redirect"
    return "unresolved"


def _ndr_from_row(row: dict[str, Any]) -> NdrEvent:
    reason = {
        "ADDRESS_ISSUE": "ADDRESS_ISSUE",
        "COD_NOT_READY": "COD_NOT_READY",
        "CUSTOMER_REFUSED": "CUSTOMER_REFUSED",
    }.get(row["reason_code"], "CUSTOMER_NOT_REACHABLE")
    return NdrEvent(
        ndr_id=str(row["conversation_id"]),
        awb="EVAL-" + str(row["conversation_id"]),
        brand=str(row.get("brand") or "Brand"),
        reason_code=reason,
        courier_remark="delivery attempt failed",
        attempt_no=1,
        attempted_at="2026-12-21T09:00:00Z",
        payment_mode="COD",
        cod_amount=499,
        customer=Customer("Sample Customer", "9000000000", row.get("language")),
        address=Address("Existing address", str(row.get("city") or ""), "411001"),
        items=(),
    )


def evaluate_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    store = WorkflowStore("sqlite://")
    now = lambda: datetime(2026, 12, 21, 10, 0, tzinfo=IST)
    outcome_counts: Counter[str] = Counter()
    outcome_correct = 0
    by_language: dict[str, Counter[str]] = {}
    address_totals = Counter()
    rejected_pincode_totals = Counter()
    try:
        for row in rows:
            gold = row["gold"]
            rejected_pincode = gold.get("must_reject_pincode")
            tms = OfflineTms(rejected_pincode)
            agent = ConversationAgent(store, tms, clock=now)
            started = agent.start(_ndr_from_row(row))
            replies = list(started.messages)
            for text in row["customer_turns"]:
                turn = agent.handle_message(started.conversation_id, text)
                replies.extend(turn.messages)
                if turn.action_queued:
                    agent.process_next_action(started.conversation_id)

            conversation = store.get_conversation(started.conversation_id)
            expected = str(gold["action"])
            actual = _classify(
                len(row["customer_turns"]),
                tms.writes,
                conversation.status,
                replies,
            )
            outcome_counts[f"{expected}:{actual}"] += 1
            outcome_correct += int(expected == actual)
            language = str(row.get("language") or "unknown")
            by_language.setdefault(language, Counter())
            by_language[language]["total"] += 1
            by_language[language]["correct"] += int(expected == actual)

            if expected == "address_update":
                address_totals["total"] += 1
                address_write = next(
                    (args for action, args in tms.writes if action == "address"),
                    None,
                )
                if address_write:
                    _, line1, landmark, city, pincode, _key = address_write
                    fields_match = all(
                        _normalize(actual_value) == _normalize(expected_value)
                        for actual_value, expected_value in (
                            (line1, gold.get("line1")),
                            (landmark, gold.get("landmark")),
                            (city, row.get("city")),
                            (pincode, gold.get("pincode")),
                        )
                    )
                    address_totals["write_queued"] += 1
                    address_totals["exact_field_sets"] += int(fields_match)
                    for actual_value, expected_value in (
                        (line1, gold.get("line1")),
                        (landmark, gold.get("landmark")),
                        (city, row.get("city")),
                        (pincode, gold.get("pincode")),
                    ):
                        address_totals["fields_checked"] += 1
                        address_totals["fields_matched"] += int(
                            _normalize(actual_value) == _normalize(expected_value)
                        )

            if rejected_pincode:
                rejected_pincode_totals["invalid_samples"] += 1
                rejected_pincode_totals["not_written"] += int(
                    not any(
                        action == "address"
                        and _normalize(args[4]) == _normalize(rejected_pincode)
                        for action, args in tms.writes
                    )
                )
    finally:
        store.close()

    return {
        "samples": len(rows),
        "outcome_accuracy": outcome_correct / len(rows) if rows else 0.0,
        "outcome_confusion": dict(sorted(outcome_counts.items())),
        "outcome_accuracy_by_language": {
            language: {
                "correct": counts["correct"],
                "total": counts["total"],
                "accuracy": counts["correct"] / counts["total"],
            }
            for language, counts in sorted(by_language.items())
        },
        "address_updates": {
            "expected": address_totals["total"],
            "write_queued": address_totals["write_queued"],
            "exact_field_sets": address_totals["exact_field_sets"],
            "field_accuracy": (
                address_totals["fields_matched"] / address_totals["fields_checked"]
                if address_totals["fields_checked"]
                else 0.0
            ),
        },
        "invalid_pincodes": {
            "labeled_invalid": rejected_pincode_totals["invalid_samples"],
            "not_written_to_tms": rejected_pincode_totals["not_written"],
        },
        "external_tms_writes": 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "dataset",
        nargs="?",
        type=Path,
        default=Path("sample_conversations.jsonl"),
    )
    args = parser.parse_args()
    with args.dataset.open(encoding="utf-8") as source:
        rows = [json.loads(line) for line in source if line.strip()]
    print(json.dumps(evaluate_rows(rows), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
