import json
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
