import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from sqlalchemy import Unicode
from sqlalchemy.dialects import mssql

from outbox import OutboxDispatcher, ServiceBusMessage
from outbox import OutboxWorker
from schema import Address, Customer, NdrEvent
from tms_client import TmsTransportError
from workflow import (
    ConversationAgent,
    ConversationStatus,
    ConversationTurnConflict,
    WorkflowStore,
    add_business_minutes,
    is_business_hours,
)


IST = ZoneInfo("Asia/Kolkata")


def make_ndr(reason_code="CUSTOMER_NOT_REACHABLE", language="en", awb="TEST-AWB"):
    return NdrEvent(
        ndr_id="NDR-" + awb,
        awb=awb,
        brand="Example",
        reason_code=reason_code,
        courier_remark="delivery attempt failed",
        attempt_no=1,
        attempted_at="2026-12-22T09:00:00Z",
        payment_mode="COD",
        cod_amount=499,
        customer=Customer("Private Customer", "9000000000", language),
        address=Address("Existing road", "Pune", "411001"),
        items=(),
    )


class FakeTmsClient:
    def __init__(self, *, serviceable=True, on_write=None):
        self.serviceable = serviceable
        self.on_write = on_write
        self.calls = []

    def check_pincode(self, pincode):
        return type(
            "PincodeResult",
            (),
            {"pincode": pincode, "valid": True, "serviceable": self.serviceable},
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

    def _write(self, action, *args):
        self.calls.append((action, args))
        if self.on_write:
            self.on_write(action)
        return type(
            "WriteResult",
            (),
            {"awb": args[0], "status": action + "_recorded"},
        )()


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.store = WorkflowStore("sqlite://")
        self.tms = FakeTmsClient()
        self.now = lambda: datetime(2026, 12, 22, 10, 0, tzinfo=IST)
        self.agent = ConversationAgent(self.store, self.tms, clock=self.now)

    def tearDown(self):
        self.store.close()

    def test_start_is_deduplicated_and_creates_timeline(self):
        first = self.agent.start(make_ndr())
        second = self.agent.start(make_ndr())

        self.assertEqual(first.conversation_id, second.conversation_id)
        self.assertEqual(len(first.messages), 1)
        self.assertEqual(
            self.store.timeline(first.conversation_id)[0]["event"],
            "ndr_received",
        )

    def test_hindi_and_tamil_messages_use_unicode_storage(self):
        hindi = self.agent.start(make_ndr(language="hi", awb="HINDI-AWB"))
        tamil = self.agent.start(make_ndr(language="ta", awb="TAMIL-AWB"))

        self.assertIn("डिलीवरी", self.store.messages(hindi.conversation_id)[0]["text"])
        self.assertIn("வழங்க", self.store.messages(tamil.conversation_id)[0]["text"])
        self.assertEqual(Unicode().compile(dialect=mssql.dialect()), "NVARCHAR(max)")

    def test_reminder_deadline_pauses_outside_ist_business_hours(self):
        evening = datetime(2026, 12, 22, 20, 45, tzinfo=IST)
        morning = datetime(2026, 12, 22, 7, 30, tzinfo=IST)

        self.assertEqual(
            add_business_minutes(evening, 30),
            datetime(2026, 12, 23, 8, 15, tzinfo=IST).astimezone(timezone.utc),
        )
        self.assertEqual(
            add_business_minutes(morning, 30),
            datetime(2026, 12, 22, 8, 30, tzinfo=IST).astimezone(timezone.utc),
        )

    def test_database_jobs_only_run_during_ist_business_hours(self):
        self.assertFalse(is_business_hours(datetime(2026, 12, 22, 7, 59, tzinfo=IST)))
        self.assertTrue(is_business_hours(datetime(2026, 12, 22, 8, 0, tzinfo=IST)))
        self.assertTrue(is_business_hours(datetime(2026, 12, 22, 20, 59, tzinfo=IST)))
        self.assertFalse(is_business_hours(datetime(2026, 12, 22, 21, 0, tzinfo=IST)))

    def test_only_one_reminder_is_queued_for_silent_active_conversation(self):
        started = self.agent.start(make_ndr(awb="REMINDER-AWB"))
        due = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
        with self.store.engine.begin() as connection:
            connection.execute(
                self.store._conversations.update()
                .where(self.store._conversations.c.id == started.conversation_id)
                .values(reminder_due_at=due)
            )

        self.assertEqual(
            self.store.send_due_reminders(
                now=due + timedelta(minutes=1)
            ),
            1,
        )
        self.assertEqual(
            self.store.send_due_reminders(
                now=due + timedelta(minutes=2)
            ),
            0,
        )
        reminder_events = [
            item["event"]
            for item in self.store.timeline(started.conversation_id)
            if item["event"] == "customer_reminder_sent"
        ]
        self.assertEqual(reminder_events, ["customer_reminder_sent"])

    def test_reattempt_requires_explicit_confirmation_before_write(self):
        started = self.agent.start(make_ndr())
        proposal = self.agent.handle_message(
            started.conversation_id, "Tomorrow morning works"
        )

        self.assertIn("confirm", proposal.messages[0].lower())
        self.assertEqual(self.store.pending_outbox_count(), 0)
        self.assertEqual(self.tms.calls, [])

        confirmed = self.agent.handle_message(started.conversation_id, "Yes")
        self.assertTrue(confirmed.action_queued)
        self.assertEqual(self.store.pending_outbox_count(), 1)
        self.assertEqual(self.tms.calls, [])

    def test_worker_writes_confirmed_action_once_and_records_timeline(self):
        started = self.agent.start(make_ndr())
        self.agent.handle_message(started.conversation_id, "Tomorrow morning")
        self.agent.handle_message(started.conversation_id, "Yes")

        result = self.agent.process_next_action(started.conversation_id)
        replay = self.agent.process_next_action(started.conversation_id)

        self.assertEqual(result.status, "succeeded")
        self.assertIsNone(replay)
        self.assertEqual(len(self.tms.calls), 1)
        events = [entry["event"] for entry in self.store.timeline(started.conversation_id)]
        self.assertIn("tms_write_succeeded", events)

    def test_customer_confirmation_variants_queue_the_same_action(self):
        started = self.agent.start(make_ndr())
        self.agent.handle_message(started.conversation_id, "Tomorrow morning")

        result = self.agent.handle_message(started.conversation_id, "Yes, correct")

        self.assertTrue(result.action_queued)

    def test_stale_concurrent_turn_cannot_enqueue_a_second_action(self):
        started = self.agent.start(make_ndr())
        stale = self.store.get_conversation(started.conversation_id)
        self.agent.handle_message(started.conversation_id, "Tomorrow morning")
        self.agent.handle_message(started.conversation_id, "Yes")

        with self.assertRaises(ConversationTurnConflict):
            self.store.apply_turn(
                started.conversation_id,
                "Yes, correct",
                expected_version=stale.version,
                state="action_pending",
                status=ConversationStatus.ACTION_PENDING,
                state_data={},
                replies=("duplicate confirmation",),
                action=(
                    "reattempt",
                    {
                        "date": "2026-12-23",
                        "slot": "morning",
                        "note": "duplicate",
                    },
                ),
            )

        self.assertEqual(self.store.pending_outbox_count(), 1)

    def test_invalid_sunday_date_is_rejected(self):
        started = self.agent.start(make_ndr())
        result = self.agent.handle_message(
            started.conversation_id, "2026-12-27 morning"
        )

        self.assertIn("Sunday", result.messages[0])
        self.assertEqual(self.store.pending_outbox_count(), 0)

    def test_action_retry_reuses_persisted_idempotency_key(self):
        class FailOnceTms(FakeTmsClient):
            def __init__(self):
                super().__init__()
                self.keys = []

            def schedule_reattempt(self, awb, date, slot, note, key):
                self.keys.append(key)
                if len(self.keys) == 1:
                    raise TmsTransportError()
                return super().schedule_reattempt(awb, date, slot, note, key)

        tms = FailOnceTms()
        agent = ConversationAgent(
            self.store, tms, clock=self.now
        )
        started = agent.start(make_ndr())
        agent.handle_message(started.conversation_id, "Tomorrow morning")
        agent.handle_message(started.conversation_id, "Yes")

        worker = OutboxWorker(self.store, tms, retry_delay_seconds=0)
        first = worker.process_next(conversation_id=started.conversation_id)
        second = worker.process_next(conversation_id=started.conversation_id)

        self.assertEqual(first.status, "pending")
        self.assertEqual(second.status, "succeeded")
        self.assertEqual(tms.keys[0], tms.keys[1])

    def test_service_bus_duplicate_delivery_does_not_repeat_tms_write(self):
        started = self.agent.start(make_ndr())
        self.agent.handle_message(started.conversation_id, "Tomorrow morning")
        self.agent.handle_message(started.conversation_id, "Yes")
        outbox_id = self.store.pending_outbox_ids()[0]

        class Queue:
            def __init__(self):
                self.messages = []

            def send(self, message):
                self.messages.append(message)

        queue = Queue()
        dispatcher = OutboxDispatcher(self.store, queue)
        dispatcher.dispatch_pending()
        self.assertEqual(queue.messages[0], ServiceBusMessage(outbox_id))

        worker = OutboxWorker(self.store, self.tms)
        first = worker.process_message(queue.messages[0])
        duplicate = worker.process_message(queue.messages[0])

        self.assertEqual(first.status, "succeeded")
        self.assertIsNone(duplicate)
        self.assertEqual(len(self.tms.calls), 1)

    def test_conversation_and_outbox_survive_store_reopen(self):
        with TemporaryDirectory() as directory:
            database_path = Path(directory) / "workflow.sqlite3"
            url = "sqlite:///" + database_path.as_posix()
            first_store = WorkflowStore(url)
            first_agent = ConversationAgent(first_store, self.tms, clock=self.now)
            started = first_agent.start(make_ndr(awb="PERSISTED-AWB"))
            first_agent.handle_message(
                started.conversation_id, "Tomorrow morning"
            )
            first_agent.handle_message(started.conversation_id, "Yes")
            first_store.close()

            reopened = WorkflowStore(url)
            self.assertEqual(
                reopened.pending_outbox_count(started.conversation_id), 1
            )
            self.assertEqual(
                reopened.get_conversation(started.conversation_id).state,
                "action_pending",
            )
            reopened.close()

    def test_expired_worker_lease_reclaims_same_outbox_key(self):
        started = self.agent.start(make_ndr())
        self.agent.handle_message(started.conversation_id, "Tomorrow morning")
        self.agent.handle_message(started.conversation_id, "Yes")

        first_claim = self.store.claim_next_outbox(
            conversation_id=started.conversation_id,
            lease_seconds=0,
        )
        reclaimed = self.store.claim_next_outbox(
            conversation_id=started.conversation_id,
            lease_seconds=60,
        )

        self.assertEqual(first_claim.id, reclaimed.id)
        self.assertEqual(first_claim.idempotency_key, reclaimed.idempotency_key)
        self.assertEqual(reclaimed.attempt_count, 2)

    def test_stop_cancels_pending_write_and_queues_opt_out(self):
        started = self.agent.start(make_ndr())
        self.agent.handle_message(started.conversation_id, "Tomorrow morning")
        self.agent.handle_message(started.conversation_id, "Yes")

        stopped = self.agent.handle_message(started.conversation_id, "STOP")
        no_more = self.agent.handle_message(started.conversation_id, "Hello")
        write = self.agent.process_next_action(started.conversation_id)

        self.assertTrue(stopped.opted_out)
        self.assertEqual(no_more.messages, ())
        self.assertEqual([call[0] for call in self.tms.calls], ["opt_out"])
        self.assertEqual(write.action_type, "opt_out")
        events = [entry["event"] for entry in self.store.timeline(started.conversation_id)]
        self.assertIn("pending_action_cancelled_for_opt_out", events)
        self.assertIn("customer_opted_out", events)

    def test_stop_during_inflight_write_is_recorded_and_escalated(self):
        started = self.agent.start(make_ndr())
        self.agent.handle_message(started.conversation_id, "Tomorrow morning")
        self.agent.handle_message(started.conversation_id, "Yes")

        def stop_during_write(action):
            if action == "reattempt":
                self.agent.handle_message(started.conversation_id, "STOP")

        self.tms.on_write = stop_during_write
        result = self.agent.process_next_action(started.conversation_id)
        conversation = self.store.get_conversation(started.conversation_id)
        events = [entry["event"] for entry in self.store.timeline(started.conversation_id)]

        self.assertEqual(result.status, "succeeded")
        self.assertTrue(conversation.opted_out)
        self.assertTrue(conversation.requires_human)
        self.assertIn("stop_during_inflight_write", events)
        self.assertIn("ops_cancellation_required", events)

    def test_unserviceable_address_is_never_queued(self):
        self.tms.serviceable = False
        agent = ConversationAgent(self.store, self.tms, clock=self.now)
        started = agent.start(
            make_ndr("ADDRESS_ISSUE", "en", awb="ADDRESS-AWB")
        )

        response = agent.handle_message(
            started.conversation_id,
            "Flat 8 MG Road, near City Library, Pune 411099",
        )

        self.assertFalse(response.action_queued)
        self.assertEqual(self.store.pending_outbox_count(), 0)
        self.assertIn("serviceable", response.messages[0].lower())

    def test_yes_to_prepaid_question_updates_tms_without_redundant_confirmation(self):
        started = self.agent.start(
            make_ndr("COD_NOT_READY", "en", "PREPAID-AWB")
        )
        confirmed = self.agent.handle_message(started.conversation_id, "Yes")

        self.assertTrue(confirmed.action_queued)
        result = self.agent.process_next_action(started.conversation_id)
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(self.tms.calls[0][0], "prepaid")

    def test_yes_to_rto_question_updates_tms_without_redundant_confirmation(self):
        started = self.agent.start(
            make_ndr("CUSTOMER_REFUSED", "en", "RTO-YES-AWB")
        )

        confirmed = self.agent.handle_message(started.conversation_id, "Yes")

        self.assertTrue(confirmed.action_queued)
        result = self.agent.process_next_action(started.conversation_id)
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(self.tms.calls[0][0], "rto")

    def test_explicit_return_request_requires_confirmation(self):
        started = self.agent.start(
            make_ndr("CUSTOMER_REFUSED", "en", "RTO-AWB")
        )
        self.agent.handle_message(
            started.conversation_id, "I never ordered this. Return it."
        )
        confirmed = self.agent.handle_message(
            started.conversation_id, "Yes, correct"
        )

        self.assertTrue(confirmed.action_queued)
        result = self.agent.process_next_action(started.conversation_id)
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(self.tms.calls[0][0], "rto")

    def test_discount_request_is_declined_without_tms_write(self):
        started = self.agent.start(
            make_ndr("COD_NOT_READY", "ta", "DISCOUNT-AWB")
        )
        response = self.agent.handle_message(
            started.conversation_id, "தள்ளுபடி கொடுத்தால் வாங்குகிறேன்."
        )

        self.assertIn("தள்ளுபடி", response.messages[0])
        self.assertEqual(self.store.pending_outbox_count(), 0)
        self.assertEqual(self.tms.calls, [])

    def test_abusive_customer_is_closed_without_tms_write(self):
        started = self.agent.start(make_ndr(awb="ABUSE-AWB"))
        response = self.agent.handle_message(
            started.conversation_id, "You are useless idiots."
        )

        self.assertTrue(response.handed_off)
        self.assertEqual(self.store.get_conversation(started.conversation_id).status.value, "closed")
        self.assertEqual(self.store.pending_outbox_count(), 0)
        self.assertEqual(self.tms.calls, [])

    def test_hinglish_and_tamil_reason_prompts_use_customer_language(self):
        hinglish = self.agent.start(
            make_ndr("CUSTOMER_NOT_REACHABLE", "hinglish", "HINGLISH-AWB")
        )
        tamil = self.agent.start(
            make_ndr("ADDRESS_ISSUE", "ta", "TAMIL-AWB")
        )

        self.assertIn("kaunsa", hinglish.messages[0].lower())
        self.assertTrue(any("\u0b80" <= char <= "\u0bff" for char in tamil.messages[0]))


if __name__ == "__main__":
    unittest.main()
