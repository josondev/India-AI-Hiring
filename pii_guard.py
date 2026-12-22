"""PII masking helpers for customer text sent to models or application logs."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from address_parser import AddressFields


_EMAIL = re.compile(
    r"(?<![\w.+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}(?![\w.-])",
    re.IGNORECASE,
)
_PHONE = re.compile(
    r"(?<!\w)(?:\+?91[\s().-]?)?(?:0?[6-9]\d{4}[\s.-]?\d{5})(?!\w)"
)
_PINCODE = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")
_INTRODUCED_NAME_PATTERNS = (
    re.compile(
        r"\b(?:my name is|name is|i am|i'm)\s+"
        r"(?P<name>[\w][\w.'-]*(?:\s+[\w][\w.'-]*){0,2})",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:mera\s+naam|मेरा\s+नाम)\s*"
        r"(?P<name>[\w][\w.'-]*(?:\s+[\w][\w.'-]*){0,2})",
        re.IGNORECASE,
    ),
    re.compile(
        r"என்\s+பெயர்\s*"
        r"(?P<name>[\w][\w.'-]*(?:\s+[\w][\w.'-]*){0,2})",
        re.IGNORECASE,
    ),
)


class PiiMasker:
    """Mask known customer/address values and common Indian identifiers."""

    def mask(
        self,
        text: str,
        *,
        known_names: Iterable[str] = (),
        sensitive_values: Iterable[str] = (),
    ) -> str:
        if not isinstance(text, str):
            raise TypeError("text must be a string")

        masked = text
        values = {
            value.strip()
            for value in (*tuple(known_names), *tuple(sensitive_values))
            if isinstance(value, str) and len(value.strip()) >= 2
        }
        for value in sorted(values, key=len, reverse=True):
            if value.isdigit():
                pattern = re.compile(rf"(?<!\d){re.escape(value)}(?!\d)")
            else:
                pattern = re.compile(rf"(?<!\w){re.escape(value)}(?!\w)", re.IGNORECASE)
            masked = pattern.sub("[REDACTED]", masked)

        for pattern in _INTRODUCED_NAME_PATTERNS:
            masked = pattern.sub(
                lambda match: match.group(0).replace(
                    match.group("name"), "[NAME]"
                ),
                masked,
            )
        masked = _EMAIL.sub("[EMAIL]", masked)
        masked = _PHONE.sub("[PHONE]", masked)
        masked = _PINCODE.sub("[PINCODE]", masked)
        return masked

    def mask_for_model(
        self,
        text: str,
        *,
        known_names: Iterable[str] = (),
        address_fields: AddressFields | None = None,
        address_expected: bool = False,
    ) -> str:
        if address_expected and (
            address_fields is None or not address_fields.complete
        ):
            return "[REDACTED_ADDRESS_MESSAGE]"
        sensitive_values = (
            address_fields.sensitive_values() if address_fields is not None else ()
        )
        return self.mask(
            text,
            known_names=known_names,
            sensitive_values=sensitive_values,
        )
