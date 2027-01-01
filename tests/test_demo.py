import unittest

from fastapi.testclient import TestClient

from api import create_app
from workflow import WorkflowStore


class PublicDemoTests(unittest.TestCase):
    def setUp(self):
        self.store = WorkflowStore("sqlite://")
        self.tms_clients = []
        self.app = create_app(
            eval_enabled=False,
            demo_enabled=True,
            store=self.store,
            client_factory=lambda key: self.tms_clients.append(key),
            llm_phraser=None,
        )
        self.client = TestClient(self.app)

    def tearDown(self):
        self.app.state.demo_runtime.close()
        self.store.close()

    def test_demo_pages_explain_simulation_and_show_synthetic_scenarios(self):
        page = self.client.get("/demo")
        listing = self.client.get("/api/demo/conversations")

        self.assertEqual(page.status_code, 200)
        self.assertIn("no signup", page.text.lower())
        self.assertIn("real TMS write is involved", page.text)
        self.assertEqual(len(listing.json()["conversations"]), 4)
        self.assertTrue(
            all(item["awb"].startswith("DEMO-AWB-") for item in listing.json()["conversations"])
        )
        with self.assertRaises(KeyError):
            self.store.get_conversation(listing.json()["conversations"][0]["id"])

    def test_demo_chat_handles_refusal_confirmation_without_real_tms(self):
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
        self.assertIn("temporary demo memory", page.text)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(any("confirmed" in item["text"].lower() for item in response.json()["messages"]))
        self.assertEqual(details["conversation"]["status"], "resolved")
        self.assertIn(
            "tms_write_succeeded",
            [item["event"] for item in details["timeline"]],
        )
        self.assertEqual(self.tms_clients, [])

    def test_demo_routes_are_disabled_by_default(self):
        disabled = create_app(
            eval_enabled=False,
            demo_enabled=False,
            store=WorkflowStore("sqlite://"),
            llm_phraser=None,
        )
        try:
            response = TestClient(disabled).get("/demo")
            self.assertEqual(response.status_code, 404)
        finally:
            disabled.state.workflow_store.close()


if __name__ == "__main__":
    unittest.main()
