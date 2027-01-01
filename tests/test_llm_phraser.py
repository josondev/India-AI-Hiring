import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llm_phraser import LiveReplyUnavailable, LlmPhraser


class LlmPhraserTests(unittest.TestCase):
    def test_contextual_reply_receives_recent_history_and_policy_result(self):
        phraser = LlmPhraser(api_key="test-key")
        with patch.object(
            phraser,
            "_chat",
            return_value="I remember you asked for tomorrow evening.",
        ) as chat:
            result = phraser.respond_contextually(
                "Please confirm the re-attempt for tomorrow evening.",
                "en",
                conversation_state="awaiting_confirmation",
                reason_code="CUSTOMER_NOT_REACHABLE",
                history=[
                    {"role": "assistant", "content": "What day works for delivery?"},
                    {"role": "user", "content": "Tomorrow evening, please."},
                ],
                current_customer_message="Yes, that's correct.",
            )

        payload = json.loads(chat.call_args.args[1])
        self.assertIn("recent conversation", chat.call_args.args[0].lower())
        self.assertEqual(payload["recent_history"][1]["content"], "Tomorrow evening, please.")
        self.assertEqual(payload["latest_customer_message"], "Yes, that's correct.")
        self.assertEqual(
            payload["workflow_approved_reply"],
            "Please confirm the re-attempt for tomorrow evening.",
        )
        self.assertEqual(chat.call_args.kwargs["max_tokens"], 512)
        self.assertEqual(result, "I remember you asked for tomorrow evening.")

    def test_contextual_reply_streams_tokens_and_uses_selected_model(self):
        phraser = LlmPhraser(api_key="test-key", model="openai/gpt-oss-120b")
        chunks = [
            SimpleNamespace(
                choices=[
                    SimpleNamespace(delta=SimpleNamespace(content=token))
                ]
            )
            for token in ("Please ", "choose a ", "day and slot.")
        ]
        request = {}

        def create_stream(**kwargs):
            request.update(kwargs)
            return iter(chunks)

        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create_stream)
            )
        )
        streamed = []
        with patch.object(phraser, "_get_client", return_value=client):
            reply = phraser.respond_contextually(
                "Choose a delivery day and slot.",
                "en",
                conversation_state="awaiting_reattempt",
                reason_code="CUSTOMER_NOT_REACHABLE",
                history=[],
                current_customer_message="yes please, go ahead",
                on_token=streamed.append,
            )

        self.assertEqual(reply, "Please choose a day and slot.")
        self.assertEqual("".join(streamed), reply)
        self.assertEqual(streamed, ["Please ", "choose a ", "day and slot."])
        self.assertEqual(phraser.model, "openai/gpt-oss-120b")
        self.assertEqual(request["model"], "openai/gpt-oss-120b")
        self.assertTrue(request["stream"])

    def test_default_model_is_available_on_the_pilot_groq_key(self):
        self.assertEqual(
            LlmPhraser(api_key="test-key").model,
            "openai/gpt-oss-120b",
        )

    def test_contextual_reply_fails_closed_when_live_ai_is_unavailable(self):
        with patch.dict("os.environ", {"GROQ_API_KEY": ""}):
            phraser = LlmPhraser()

        with self.assertRaises(LiveReplyUnavailable):
            phraser.respond_contextually(
                "Ask which day the customer prefers.",
                "en",
                conversation_state="awaiting_reattempt",
                reason_code="CUSTOMER_NOT_REACHABLE",
                history=[],
                current_customer_message="Can you help?",
            )


if __name__ == "__main__":
    unittest.main()
