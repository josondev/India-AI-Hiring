import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import inspect

from api import TmsKeyProtector, create_app
from outbox import OutboxWorker
from schema import Address, Customer, NdrEvent
from tms_client import TmsApiError
from workflow import WorkflowStore


TEST_KEY = "test-tenant-key-never-persisted-plaintext"


def make_ndr(awb):
    reason = "COD_NOT_READY" if awb.startswith("PREPAID") else "CUSTOMER_NOT_REACHABLE"
    language = "ta" if awb.startswith("TAMIL") else "en"
    return NdrEvent(
        ndr_id="NDR-" + awb,
        awb=awb,
        brand="Example",
        reason_code=reason,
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
    def __init__(self, *, fail_writes=0):
        self.fail_writes = fail_writes
        self.calls = []

    def get_ndr(self, awb):
        return make_ndr(awb)

    def check_pincode(self, pincode):
        return type(
            "PincodeResult",
            (),
            {"pincode": pincode, "valid": True, "serviceable": True},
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
        if self.fail_writes:
            self.fail_writes -= 1
            raise TmsApiError(500, retryable=True, retry_after_seconds=0)
        return type("WriteResult", (), {"awb": args[0], "status": "updated"})()


class EvalApiTests(unittest.TestCase):
    def setUp(self):
        self.store = WorkflowStore("sqlite://")
        self.client_factory_calls = []
        self.tms = FakeTmsClient()
        self.protector = TmsKeyProtector(Fernet.generate_key().decode("ascii"))

        def client_factory(api_key):
            self.client_factory_calls.append(api_key)
            return self.tms

        self.app = create_app(
            eval_enabled=True,
            store=self.store,
            client_factory=client_factory,
            key_protector=self.protector,
            worker_factory=lambda store, client: OutboxWorker(
                store, client, retry_delay_seconds=0
            ),
        )
        self.client = TestClient(self.app)

    def tearDown(self):
        self.store.close()

    def start_conversation(self, awb="REATTEMPT-AWB"):
        response = self.client.post(
            "/api/eval/conversations",
            json={"awb": awb, "tms_api_key": TEST_KEY},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(set(payload), {"conversation_id", "messages"})
        self.assertTrue(payload["messages"])
        return payload

    def send(self, conversation_id, text):
        return self.client.post(
            f"/api/eval/conversations/{conversation_id}/messages",
            json={"text": text},
        )

    def test_eval_routes_are_absent_when_flag_is_disabled(self):
        disabled = create_app(
            eval_enabled=False,
            store=WorkflowStore("sqlite://"),
        )
        try:
            response = TestClient(disabled).post(
                "/api/eval/conversations",
                json={"awb": "A", "tms_api_key": TEST_KEY},
            )
            self.assertEqual(response.status_code, 404)
        finally:
            disabled.state.workflow_store.close()

    def test_existing_database_is_upgraded_with_encrypted_key_column(self):
        with TemporaryDirectory() as directory:
            database_path = Path(directory) / "legacy.sqlite3"
            database_url = "sqlite:///" + database_path.as_posix()
            legacy_store = WorkflowStore(database_url)
            legacy_store.close()
            connection = sqlite3.connect(database_path)
            try:
                connection.execute(
                    "ALTER TABLE conversations DROP COLUMN tms_key_ciphertext"
                )
            finally:
                connection.close()

            upgraded_store = WorkflowStore(database_url)
            try:
                self.assertIn(
                    "tms_key_ciphertext",
                    {
                        column["name"]
                        for column in inspect(upgraded_store.engine).get_columns(
                            "conversations"
                        )
                    },
                )
            finally:
                upgraded_store.close()

    def test_start_then_confirm_returns_only_text_messages_after_writeback(self):
        started = self.start_conversation()
        proposal = self.send(started["conversation_id"], "Tomorrow morning")
        self.assertEqual(proposal.status_code, 200)
        self.assertIn("confirm", proposal.json()["messages"][0]["text"].lower())
        self.assertEqual(self.tms.calls, [])

        confirmed = self.send(started["conversation_id"], "Yes, correct")

        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        messages = confirmed.json()["messages"]
        self.assertTrue(any("being sent" in message["text"].lower() for message in messages))
        self.assertTrue(any("confirmed" in message["text"].lower() for message in messages))
        self.assertEqual(self.tms.calls[0][0], "reattempt")
        self.assertTrue(
            all(set(message) == {"text"} for message in messages)
        )

    def test_tms_key_is_encrypted_at_rest_and_used_for_followup(self):
        started = self.start_conversation()
        conversation = self.store.get_conversation(started["conversation_id"])

        self.assertNotIn(TEST_KEY, conversation.tms_key_ciphertext)
        self.assertEqual(
            self.protector.decrypt(conversation.tms_key_ciphertext),
            TEST_KEY,
        )
        self.assertEqual(self.client_factory_calls, [TEST_KEY])

        response = self.send(started["conversation_id"], "Tomorrow morning")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client_factory_calls[-1], TEST_KEY)

    def test_validation_errors_do_not_echo_tms_api_key(self):
        secret = "x" * 4097
        response = self.client.post(
            "/api/eval/conversations",
            json={"awb": "A", "tms_api_key": secret},
        )

        self.assertEqual(response.status_code, 422)
        self.assertNotIn(secret, response.text)

    def test_stop_waits_for_tms_opt_out_write_and_sends_one_ack(self):
        started = self.start_conversation()

        stopped = self.send(started["conversation_id"], "STOP")
        repeated = self.send(started["conversation_id"], "STOP")

        self.assertEqual(stopped.status_code, 200)
        self.assertEqual(len(stopped.json()["messages"]), 1)
        self.assertIn("opted out", stopped.json()["messages"][0]["text"].lower())
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(repeated.json()["messages"], [])
        self.assertEqual([call[0] for call in self.tms.calls], ["opt_out"])

    def test_rate_limited_write_returns_retryable_status_not_success(self):
        self.tms.fail_writes = 1
        started = self.start_conversation()
        self.send(started["conversation_id"], "Tomorrow morning")

        response = self.send(started["conversation_id"], "Yes")

        self.assertEqual(response.status_code, 503)
        self.assertTrue(response.json()["retryable"])
        self.assertEqual(response.json()["error"], "tms_write_retry_scheduled")

        retried = self.send(started["conversation_id"], "Yes")
        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertTrue(
            any("confirmed" in message["text"].lower() for message in retried.json()["messages"])
        )


if __name__ == "__main__":
    unittest.main()
