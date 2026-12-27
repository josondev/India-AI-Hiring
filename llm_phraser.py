"""LLM-backed reply phrasing and fallback clarifying questions via Groq.

Model: Meta Llama 3.3 70B Versatile (open-source, Apache 2.0)
API:   Groq Cloud  — https://console.groq.com
SDK:   groq>=0.9,<1.0  (official Groq Python client)

Two responsibilities only
--------------------------
1. phrase()   — rephrase a deterministic template reply to sound more natural
                in the customer's language, preserving all factual content.
2. clarify()  — when no intent matched, generate a short clarifying question
                from PII-masked customer text instead of the canned "redirect"
                menu reply.

Design principles
-----------------
* The deterministic workflow layer still makes every decision. The LLM only
  touches the *wording* of a reply the workflow has already chosen, or asks a
  one-turn clarifying question before the workflow handles the next message.
* All customer text is PII-masked by the caller (via pii_guard) before being
  passed here. This module never receives or logs raw customer PII.
* Any exception from the Groq client (timeout, rate-limit, missing key) is
  silently caught and the raw template text is returned unchanged — the system
  stays correct and testable with no credentials present.
* When GROQ_API_KEY is not set, LlmPhraser.enabled is False and both public
  methods return their fallback immediately. eval_runner.py and all unit tests
  stay fully deterministic with no network calls.

Environment variables
---------------------
GROQ_API_KEY   (required to enable)   Your Groq Cloud API key.
GROQ_MODEL     (optional)             Groq model ID.
                                      Defaults to llama-3.3-70b-versatile.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from address_parser import AddressFields

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Default model — Meta Llama 3.3 70B Versatile (open-source, Apache 2.0)
# Served by Groq with very low latency; free tier supports pilot-scale usage.
# ---------------------------------------------------------------------------
_DEFAULT_MODEL = "llama-3.3-70b-versatile"

# ---------------------------------------------------------------------------
# Language-specific system prompts
# ---------------------------------------------------------------------------
_SYSTEM_PROMPTS: dict[str, str] = {
    "en": (
        "You are a helpful, empathetic delivery-support assistant writing on behalf "
        "of a courier company. Keep replies under 3 sentences. Never promise discounts, "
        "refunds, or free delivery. Never invent facts. Reply only in English."
    ),
    "hi": (
        "आप एक सहानुभूतिपूर्ण डिलीवरी-सहायक हैं जो एक कूरियर कंपनी की ओर से लिख रहे हैं। "
        "जवाब 3 वाक्यों से कम रखें। कभी भी छूट, रिफंड या मुफ्त डिलीवरी का वादा न करें। "
        "कोई तथ्य न गढ़ें। केवल हिंदी में जवाब दें।"
    ),
    "hinglish": (
        "Aap ek helpful delivery-support assistant hain jo ek courier company ki taraf "
        "se likh rahe hain. Reply 3 sentences se choti rakhen. Kabhi discount, refund ya "
        "free delivery ka promise na karen. Koi fact mat banao. Sirf Hinglish mein reply karen."
    ),
    "ta": (
        "நீங்கள் ஒரு கூரியர் நிறுவனம் சார்பாக எழுதும் அன்பான டெலிவரி ஆதரவு உதவியாளர். "
        "பதில்கள் 3 வாக்கியங்களுக்கு குறைவாக இருக்கட்டும். எப்போதும் தள்ளுபடி, பணத்திருப்பம் "
        "அல்லது இலவச டெலிவரி வாக்குறுதி அளிக்காதீர்கள். உண்மைகளை கற்பனை செய்யாதீர்கள். "
        "தமிழிலேயே பதிலளிக்கவும்."
    ),
}

_PHRASE_USER_TEMPLATE = (
    "Rewrite the following delivery message to sound more natural and warm, "
    "without changing any facts, dates, slot times, addresses, or instructions. "
    "Do not add any new information. Output only the rewritten message.\n\n"
    "Original message:\n{template_text}"
)

_CLARIFY_USER_TEMPLATE = (
    "A customer sent the message below. You are a delivery-support assistant. "
    "Ask one short, polite clarifying question to understand what they need "
    "(reschedule, address correction, prepaid switch, or return). "
    "Do not guess or assume. Output only the clarifying question.\n\n"
    "Customer message:\n{masked_text}"
)

# Safety guards
_MAX_PHRASE_LENGTH_MULTIPLIER = 2.5  # reject LLM responses much longer than template
_MAX_CLARIFY_CHARS = 300             # clarifying questions must stay short


class LlmPhraser:
    """Reply phrasing and clarifying questions backed by Groq + Llama 3.3 70B.

    Usage::

        phraser = LlmPhraser.from_environment()   # reads GROQ_API_KEY from env
        if phraser.enabled:
            better = phraser.phrase("We couldn't deliver your order.", "hinglish")

    If GROQ_API_KEY is not set, ``phraser.enabled`` is False and every call
    returns its fallback without touching the network.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: float = 8.0,
    ) -> None:
        self._api_key = api_key or os.environ.get("GROQ_API_KEY", "")
        self._model = model or os.environ.get("GROQ_MODEL", _DEFAULT_MODEL)
        self._timeout = timeout_seconds
        self._client: object | None = None  # lazy-initialised on first use

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        """True when a Groq API key is available."""
        return bool(self._api_key)

    @property
    def model(self) -> str:
        return self._model

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_client(self) -> object:
        """Lazy-init the Groq client on first real call."""
        if self._client is not None:
            return self._client
        try:
            from groq import Groq  # noqa: PLC0415
        except ImportError as exc:
            raise RuntimeError(
                "groq package is not installed. "
                "Add 'groq>=0.9,<1.0' to requirements.txt and run pip install."
            ) from exc
        self._client = Groq(api_key=self._api_key, timeout=self._timeout)
        return self._client

    def _chat(self, system: str, user: str) -> str:
        """Single synchronous chat completion. Returns stripped response text."""
        client = self._get_client()
        response = client.chat.completions.create(  # type: ignore[union-attr]
            model=self._model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=256,
            temperature=0.4,
        )
        return response.choices[0].message.content.strip()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def phrase(
        self,
        template_text: str,
        language: str,
        *,
        masked_customer_text: str | None = None,
    ) -> str:
        """Return a naturally phrased version of *template_text*.

        Falls back to *template_text* unchanged on any error or when disabled.

        Parameters
        ----------
        template_text:
            The deterministic template reply to rephrase.
        language:
            One of "en", "hi", "hinglish", "ta".
        masked_customer_text:
            Reserved for future context injection (already PII-masked by caller).
            Not currently sent to the model.
        """
        if not self.enabled or not template_text.strip():
            return template_text
        try:
            system = _SYSTEM_PROMPTS.get(language, _SYSTEM_PROMPTS["en"])
            user = _PHRASE_USER_TEMPLATE.format(template_text=template_text)
            result = self._chat(system, user)
            # Hallucination guard: reject suspiciously long responses
            if len(result) > len(template_text) * _MAX_PHRASE_LENGTH_MULTIPLIER:
                logger.warning(
                    "llm_phraser: phrase() response too long (len=%d), using template",
                    len(result),
                )
                return template_text
            if not result:
                return template_text
            return result
        except Exception:  # noqa: BLE001
            logger.warning("llm_phraser: phrase() failed, using template", exc_info=True)
            return template_text

    def clarify(
        self,
        masked_customer_text: str,
        language: str,
        *,
        fallback_text: str,
    ) -> str:
        """Return a short clarifying question from PII-masked customer text.

        Falls back to *fallback_text* (the canned redirect template) on any
        error, when disabled, or when the input is a PII sentinel.

        Parameters
        ----------
        masked_customer_text:
            Customer message already processed through pii_guard.mask_for_model().
        language:
            One of "en", "hi", "hinglish", "ta".
        fallback_text:
            The canned template["redirect"] string to return if LLM is unavailable.
        """
        if not self.enabled or not masked_customer_text.strip():
            return fallback_text
        # Never send PII sentinel values to the model
        if masked_customer_text.startswith("[REDACTED"):
            return fallback_text
        try:
            system = _SYSTEM_PROMPTS.get(language, _SYSTEM_PROMPTS["en"])
            user = _CLARIFY_USER_TEMPLATE.format(masked_text=masked_customer_text)
            result = self._chat(system, user)
            if not result or len(result) > _MAX_CLARIFY_CHARS:
                return fallback_text
            return result
        except Exception:  # noqa: BLE001
            logger.warning("llm_phraser: clarify() failed, using fallback", exc_info=True)
            return fallback_text

    @classmethod
    def from_environment(cls) -> "LlmPhraser":
        """Construct from environment variables.

        Returns a disabled (non-calling) instance when GROQ_API_KEY is absent,
        so callers never need to guard against None.
        """
        return cls()
