import unittest

from eval_runner import evaluate_rows


class EvaluationRunnerTests(unittest.TestCase):
    def test_replays_without_external_tms_writes(self):
        result = evaluate_rows(
            [
                {
                    "conversation_id": "NO-REPLY-1",
                    "reason_code": "CUSTOMER_NOT_REACHABLE",
                    "language": "en",
                    "city": "Pune",
                    "brand": "Example",
                    "customer_turns": [],
                    "gold": {"action": "no_reply"},
                }
            ]
        )

        self.assertEqual(result["samples"], 1)
        self.assertEqual(result["outcome_accuracy"], 1.0)
        self.assertEqual(result["external_tms_writes"], 0)


if __name__ == "__main__":
    unittest.main()
