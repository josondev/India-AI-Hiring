"""Encryption helpers for tenant credentials persisted in the workflow database."""

from __future__ import annotations

import os

from cryptography.fernet import Fernet, InvalidToken


class TmsKeyProtector:
    """Encrypt tenant keys using an application key sourced from Key Vault."""

    def __init__(self, encryption_key: str):
        try:
            self._fernet = Fernet(encryption_key.encode("ascii"))
        except (ValueError, UnicodeEncodeError) as error:
            raise ValueError("TMS key encryption key is invalid") from error

    @classmethod
    def from_environment(cls) -> TmsKeyProtector:
        key = os.environ.get("TMS_KEY_ENCRYPTION_KEY")
        if not key:
            raise RuntimeError(
                "TMS_KEY_ENCRYPTION_KEY must be configured from Azure Key Vault"
            )
        return cls(key)

    def encrypt(self, secret: str) -> str:
        return self._fernet.encrypt(secret.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeEncodeError, UnicodeDecodeError) as error:
            raise RuntimeError("Stored TMS credential cannot be decrypted") from error
