"""Signed, expiring customer-chat links."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class ChatTokenSigner:
    def __init__(self, secret: str, *, ttl_seconds: int = 7 * 24 * 60 * 60):
        if len(secret.encode("utf-8")) < 32:
            raise ValueError("chat signing key must contain at least 32 bytes")
        if ttl_seconds < 60:
            raise ValueError("chat token lifetime must be at least one minute")
        self._secret = secret.encode("utf-8")
        self._ttl_seconds = ttl_seconds

    @classmethod
    def from_environment(cls) -> ChatTokenSigner:
        secret = os.environ.get("CHAT_LINK_SIGNING_KEY")
        if not secret:
            raise RuntimeError("CHAT_LINK_SIGNING_KEY is not configured")
        return cls(secret)

    def issue(self, conversation_id: str, *, now: int | None = None) -> str:
        issued_at = int(time.time()) if now is None else now
        payload = json.dumps(
            {"sub": conversation_id, "exp": issued_at + self._ttl_seconds},
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        encoded = _b64encode(payload)
        signature = hmac.new(
            self._secret,
            encoded.encode("ascii"),
            hashlib.sha256,
        ).digest()
        return f"{encoded}.{_b64encode(signature)}"

    def verify(self, token: str, *, now: int | None = None) -> str:
        try:
            encoded, supplied_signature = token.split(".", 1)
            expected_signature = hmac.new(
                self._secret,
                encoded.encode("ascii"),
                hashlib.sha256,
            ).digest()
            if not hmac.compare_digest(
                expected_signature, _b64decode(supplied_signature)
            ):
                raise ValueError("invalid chat token")
            payload = json.loads(_b64decode(encoded))
            conversation_id = payload["sub"]
            expires_at = payload["exp"]
            current_time = int(time.time()) if now is None else now
            if (
                not isinstance(conversation_id, str)
                or not conversation_id
                or not isinstance(expires_at, int)
                or expires_at <= current_time
            ):
                raise ValueError("invalid chat token")
            return conversation_id
        except (ValueError, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("invalid chat token") from None
