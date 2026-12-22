import unittest

from chat_security import ChatTokenSigner


class ChatTokenSignerTests(unittest.TestCase):
    def setUp(self):
        self.signer = ChatTokenSigner(
            "a-test-signing-key-that-is-at-least-32-bytes",
            ttl_seconds=300,
        )

    def test_signed_link_is_bound_to_conversation_and_expires(self):
        token = self.signer.issue("conversation-123", now=1000)

        self.assertEqual(self.signer.verify(token, now=1299), "conversation-123")
        with self.assertRaises(ValueError):
            self.signer.verify(token, now=1300)

    def test_modified_token_is_rejected(self):
        token = self.signer.issue("conversation-123", now=1000)
        encoded, signature = token.split(".", 1)

        with self.assertRaises(ValueError):
            self.signer.verify(encoded + "x." + signature, now=1001)

    def test_short_signing_key_is_rejected(self):
        with self.assertRaises(ValueError):
            ChatTokenSigner("too-short")


if __name__ == "__main__":
    unittest.main()
