import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api import create_app
from llm_phraser import LiveReplyUnavailable, LlmPhraser
from workflow import WorkflowStore


class FakeLivePhraser(LlmPhraser):
    def __init__(self):
        super().__init__(api_key="test-only")
        self.calls = []
        self.fail_on_call = None

    def respond_contextually(
        self,
        approved_reply,
        language,
        *,
        conversation_state,
        reason_code,
        history,
        current_customer_message,
        on_token=None,
    ):
        self.calls.append(
            {
                "approved_reply": approved_reply,
                "language": language,
                "conversation_state": conversation_state,
                "reason_code": reason_code,
                "history": list(history),
                "current_customer_message": current_customer_message,
            }
        )
        if self.fail_on_call == len(self.calls):
            raise LiveReplyUnavailable("Test-only live model failure")
        reply = f"Live AI response based on your message and chat history. {approved_reply}"
        if on_token is not None:
            for token in (reply[:18], reply[18:47], reply[47:]):
                if token:
                    on_token(token)
        return reply


class PublicDemoTests(unittest.TestCase):
    def setUp(self):
        self.store = WorkflowStore("sqlite://")
        self.tms_clients = []
        self.phraser = FakeLivePhraser()
        self.app = create_app(
            eval_enabled=False,
            demo_enabled=True,
            store=self.store,
            client_factory=lambda key: self.tms_clients.append(key),
            llm_phraser=self.phraser,
        )
        self.client = TestClient(self.app)
        self.client.get("/demo")

    def tearDown(self):
        for runtime, _last_access in self.app.state.demo_sessions.values():
            runtime.close()
        self.store.close()

    def test_demo_page_explains_live_ai_and_shows_private_synthetic_scenarios(self):
        page = self.client.get("/demo")
        listing = self.client.get("/api/demo/conversations")

        self.assertEqual(page.status_code, 200)
        self.assertIn("replies are generated in real time", page.text)
        self.assertIn("private temporary session", page.text)
        self.assertIn("no real delivery system", page.text)
        self.assertEqual(len(listing.json()["conversations"]), 4)
        self.assertTrue(
            all(item["awb"].startswith("DEMO-AWB-") for item in listing.json()["conversations"])
        )
        with self.assertRaises(KeyError):
            self.store.get_conversation(listing.json()["conversations"][0]["id"])

    def test_health_and_public_demo_do_not_initialize_the_primary_database(self):
        with patch(
            "api.WorkflowStore",
            side_effect=AssertionError("The primary database should stay lazy."),
        ):
            app = create_app(
                eval_enabled=False,
                demo_enabled=True,
                llm_phraser=self.phraser,
            )
            client = TestClient(app)
            try:
                self.assertEqual(client.get("/healthz").status_code, 200)
                self.assertEqual(client.get("/demo").status_code, 200)
                self.assertEqual(
                    len(
                        client.get("/api/demo/conversations").json()[
                            "conversations"
                        ]
                    ),
                    4,
                )
                self.assertIsNone(app.state.workflow_store)
            finally:
                for runtime, _last_access in app.state.demo_sessions.values():
                    runtime.close()

    def test_demo_chat_uses_live_context_and_simulates_confirmed_action(self):
        listing = self.client.get("/api/demo/conversations").json()["conversations"]
        refusal = next(
            item for item in listing if item["reason_code"] == "CUSTOMER_REFUSED"
        )
        conversation_id = refusal["id"]

        page = self.client.get(f"/demo/chat/{conversation_id}")
        response = self.client.post(
            f"/api/demo/conversations/{conversation_id}/messages",
            json={"text": "YES"},
        )
        details = self.client.get(
            f"/api/demo/conversations/{conversation_id}"
        ).json()

        self.assertEqual(page.status_code, 200)
        self.assertIn("Live AI responses use this conversation", page.text)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(
            any("Live AI response" in item["text"] for item in response.json()["messages"])
        )
        self.assertTrue(
            any("simulated update" in item["text"] for item in response.json()["messages"])
        )
        self.assertFalse(
            any(
                "Update delivery system ko bhej diya hai" in item["text"]
                for item in response.json()["messages"]
            )
        )
        self.assertEqual(details["conversation"]["status"], "resolved")
        self.assertIn(
            "tms_write_succeeded",
            [item["event"] for item in details["timeline"]],
        )
        self.assertTrue(self.phraser.calls)
        self.assertTrue(self.phraser.calls[-1]["history"])
        self.assertEqual(self.phraser.calls[-1]["current_customer_message"], "")
        self.assertEqual(self.tms_clients, [])

    def test_demo_message_stream_preserves_order_and_streams_reply_tokens(self):
        conversations = self.client.get(
            "/api/demo/conversations"
        ).json()["conversations"]
        conversation = next(
            item
            for item in conversations
            if item["reason_code"] == "CUSTOMER_NOT_REACHABLE"
        )

        response = self.client.post(
            f"/api/demo/conversations/{conversation['id']}/messages/stream",
            json={"text": "yes please, go ahead"},
        )

        events = [
            json.loads(line[6:])
            for line in response.text.splitlines()
            if line.startswith("data: ")
        ]
        event_types = [event["type"] for event in events]
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "text/event-stream; charset=utf-8")
        self.assertEqual(event_types[0], "customer")
        self.assertLess(event_types.index("assistant_start"), event_types.index("assistant_token"))
        self.assertLess(event_types.index("assistant_token"), event_types.index("assistant_end"))
        self.assertLess(event_types.index("assistant_end"), event_types.index("complete"))
        self.assertEqual(event_types[-1], "end")
        streamed_text = "".join(
            event["text"] for event in events if event["type"] == "assistant_token"
        )
        completed_messages = next(
            event["messages"] for event in events if event["type"] == "complete"
        )
        self.assertEqual(completed_messages[0]["direction"], "customer")
        self.assertEqual(completed_messages[-1]["text"], streamed_text)

    def test_demo_masks_pii_and_isolates_each_visitor_session(self):
        conversations = self.client.get(
            "/api/demo/conversations"
        ).json()["conversations"]
        unreachable = next(
            item
            for item in conversations
            if item["reason_code"] == "CUSTOMER_NOT_REACHABLE"
        )
        response = self.client.post(
            f"/api/demo/conversations/{unreachable['id']}/messages",
            json={"text": "My phone is 9876543210. Can I reschedule?"},
        )
        self.assertEqual(response.status_code, 200)
        call = self.phraser.calls[-1]
        self.assertNotIn("9876543210", str(call))
        self.assertIn("[PHONE]", call["current_customer_message"])
        self.assertTrue(call["history"])

        other_client = TestClient(self.app)
        other_client.get("/demo")
        other_conversations = other_client.get(
            "/api/demo/conversations"
        ).json()["conversations"]
        self.assertNotEqual(
            {item["id"] for item in conversations},
            {item["id"] for item in other_conversations},
        )
        self.assertEqual(
            other_client.get(
                f"/api/demo/conversations/{unreachable['id']}"
            ).status_code,
            404,
        )

    def test_live_ai_failure_after_action_reports_the_simulated_write(self):
        conversations = self.client.get(
            "/api/demo/conversations"
        ).json()["conversations"]
        refusal = next(
            item for item in conversations if item["reason_code"] == "CUSTOMER_REFUSED"
        )
        self.phraser.fail_on_call = len(self.phraser.calls) + 2

        response = self.client.post(
            f"/api/demo/conversations/{refusal['id']}/messages",
            json={"text": "YES"},
        )
        details = self.client.get(
            f"/api/demo/conversations/{refusal['id']}"
        ).json()

        self.assertEqual(response.status_code, 503)
        self.assertTrue(response.json()["action_completed"])
        self.assertIn("simulated action completed", response.json()["message"])
        self.assertEqual(details["conversation"]["status"], "resolved")
        self.assertEqual(
            [item["event"] for item in details["timeline"]].count("tms_write_succeeded"),
            1,
        )
        self.assertFalse(
            any("simulated update completed" in item["text"] for item in details["messages"])
        )

    def test_live_ai_failure_before_action_does_not_save_a_canned_reply(self):
        class UnavailablePhraser(FakeLivePhraser):
            @property
            def enabled(self):
                return False

        store = WorkflowStore("sqlite://")
        app = create_app(
            eval_enabled=False,
            demo_enabled=True,
            store=store,
            llm_phraser=UnavailablePhraser(),
        )
        client = TestClient(app)
        try:
            client.get("/demo")
            conversation = client.get(
                "/api/demo/conversations"
            ).json()["conversations"][0]
            before = client.get(
                f"/api/demo/conversations/{conversation['id']}"
            ).json()["messages"]

            response = client.post(
                f"/api/demo/conversations/{conversation['id']}/messages",
                json={"text": "Can you help me?"},
            )
            after = client.get(
                f"/api/demo/conversations/{conversation['id']}"
            ).json()["messages"]

            self.assertEqual(response.status_code, 503)
            self.assertFalse(response.json()["action_completed"])
            self.assertIn("No canned response was sent", response.json()["message"])
            self.assertEqual(after, before)
        finally:
            for runtime, _last_access in app.state.demo_sessions.values():
                runtime.close()
            store.close()

    def test_demo_routes_are_disabled_by_default(self):
        disabled = create_app(
            eval_enabled=False,
            demo_enabled=False,
            store=WorkflowStore("sqlite://"),
        )
        try:
            response = TestClient(disabled).get("/demo")
            self.assertEqual(response.status_code, 404)
        finally:
            disabled.state.workflow_store.close()


if __name__ == "__main__":
    unittest.main()
