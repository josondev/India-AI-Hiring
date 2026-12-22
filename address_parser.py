"""Deterministic extraction of address fields from customer chat turns."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable


_PINCODE = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")
_PIN_LABEL = re.compile(
    r"(?:\bpincodes?\b|\bpins?\b|पिन(?:कोड)?|அஞ்சல்\s*குறியீடு)",
    re.IGNORECASE,
)
_SENTENCE_BREAK = re.compile(r"[\n.!?।;]+")
_SPACE = re.compile(r"\s+")

_DEFAULT_CITY_ALIASES = {
    "Bengaluru": (
        "Bengaluru", "Bangalore", "बेंगलुरु", "बैंगलोर", "பெங்களூர்", "பெங்களூரு"
    ),
    "Mumbai": ("Mumbai", "Bombay", "मुंबई", "मुम्बई", "மும்பை"),
    "Delhi": ("Delhi", "New Delhi", "दिल्ली", "தिल्ली"),
    "Pune": ("Pune", "पुणे", "புனே"),
    "Hyderabad": ("Hyderabad", "हैदराबाद", "ஹைதராபாத்"),
    "Chennai": ("Chennai", "Madras", "चेन्नई", "சென்னை"),
    "Coimbatore": ("Coimbatore", "கோயம்புத்தூர்", "கோவை"),
    "Lucknow": ("Lucknow", "लखनऊ", "லக்னோ"),
    "Patna": ("Patna", "पटना", "பாட்னா"),
    "Jaipur": ("Jaipur", "जयपुर", "ஜெய்ப்பூர்"),
    "Ahmedabad": ("Ahmedabad", "अहमदाबाद", "அகமதாபாத்"),
    "Kolkata": ("Kolkata", "Calcutta", "कोलकाता", "கொல்கத்தா"),
    "Kochi": ("Kochi", "Cochin", "कोच्चि", "கொச்சி"),
    "Gurugram": ("Gurugram", "Gurgaon", "गुरुग्राम", "குருகிராம்"),
    "Noida": ("Noida", "नोएडा", "நொய்டா"),
}

_LANDMARK_LABEL = re.compile(
    r"(?:\blandmark\b|लैंडमार्क|அடையாளம்)\s*(?::|is\b|-)?\s*",
    re.IGNORECASE,
)
_LANDMARK_PREFIX = re.compile(
    r"\b(?:near|nearby)\b\s*|"
    r"\bke\s+(?:paas|pass)\b\s*|"
    r"\b(?:paas\s+mein|paas\s+me|pas)\b\s*|"
    r"के\s*पास|पास\s*में|नज़दीक|निकट|"
    r"அருகில்|அருகே|பக்கம்|பக்கத்தில்",
    re.IGNORECASE,
)
_LANDMARK_SUFFIX = re.compile(
    r"(?P<value>[^,;.!?।]+?)\s*"
    r"(?:\bke\s+(?:paas|pass)\b|\bpaas\s+mein\b|\bpas\b|"
    r"के\s*पास|पास\s*में|नज़दीक|निकट|அருகில்|அருகே|பக்கம்|பக்கத்தில்)",
    re.IGNORECASE,
)
_INTRO_PREFIX = re.compile(
    r"^(?:(?:the|my|new|corrected)\s+)?address\s*(?::|is\b)?\s*|"
    r"^(?:முகவரி|புதிய\s+முகவரி)\s*[:：-]?\s*|"
    r"^(?:पता|मेरा\s+पता)\s*[:：-]?\s*",
    re.IGNORECASE,
)
_ADDRESS_LABEL_WITH_COLON = re.compile(
    r"(?:\b(?:correct(?:ed)?\s+)?address\b|முகவரி|புதிய\s+முகவரி|"
    r"(?:मेरा\s+)?पता)\s*[:：]\s*",
    re.IGNORECASE,
)
_HOUSE_CODE = re.compile(r"(?<!\w)[A-Z]{1,3}[-/]\d{1,5}(?!\d)", re.IGNORECASE)
_ADDRESS_MARKER = re.compile(
    r"\b(?:flat|house|h\.?\s*no\.?|plot|door\s*no\.?|building|"
    r"apartment|apartments|floor|block|sector|street|road|cross|lane|"
    r"nagar|colony|village|ward)\b|"
    r"வீட்டு\s*எண்|தெரு|நகர்|சாலை|கதவு\s*எண்",
    re.IGNORECASE,
)


@dataclass(frozen=True, repr=False)
class AddressFields:
    line1: str | None = None
    landmark: str | None = None
    city: str | None = None
    pincode: str | None = None

    @property
    def complete(self) -> bool:
        return all((self.line1, self.landmark, self.city, self.pincode))

    def sensitive_values(self) -> tuple[str, ...]:
        return tuple(
            value
            for value in (self.line1, self.landmark, self.city, self.pincode)
            if value
        )


class AddressParser:
    def __init__(self, known_cities: Iterable[str] = ()) -> None:
        aliases: list[tuple[str, str]] = [
            (alias, canonical)
            for canonical, names in _DEFAULT_CITY_ALIASES.items()
            for alias in names
        ]
        aliases.extend((city.strip(), city.strip()) for city in known_cities if city.strip())
        self._city_aliases = tuple(
            sorted(aliases, key=lambda pair: len(pair[0]), reverse=True)
        )

    def parse(
        self, text: str, *, fallback_city: str | None = None
    ) -> AddressFields:
        if not isinstance(text, str) or not text.strip():
            return AddressFields()

        normalized = _SPACE.sub(" ", text).strip()
        pincode_matches = list(_PINCODE.finditer(normalized))
        pincode_match = pincode_matches[-1] if pincode_matches else None
        pincode = pincode_match.group(0) if pincode_match else None
        city_match = self._find_city(normalized)
        city = city_match[2] if city_match else self._canonical_city(fallback_city)
        landmark_match = self._find_landmark(normalized)
        landmark = landmark_match[2] if landmark_match else None

        line1 = self._extract_line1(
            normalized,
            pincode_match.span() if pincode_match else None,
            city_match[:2] if city_match else None,
            landmark_match[:2] if landmark_match else None,
        )
        return AddressFields(
            line1=line1,
            landmark=landmark,
            city=city,
            pincode=pincode,
        )

    def _find_city(self, text: str) -> tuple[int, int, str] | None:
        for alias, canonical in self._city_aliases:
            pattern = re.compile(
                rf"(?<!\w){re.escape(alias)}(?!\w)", re.IGNORECASE
            )
            match = pattern.search(text)
            if match:
                return match.start(), match.end(), canonical
        return None

    def _canonical_city(self, city: str | None) -> str | None:
        if not city:
            return None
        found = self._find_city(city.strip())
        return found[2] if found else city.strip()

    def _find_landmark(self, text: str) -> tuple[int, int, str] | None:
        label = _LANDMARK_LABEL.search(text)
        if label:
            start = label.end()
            end = self._field_end(text, start)
            value = self._clean_value(text[start:end])
            if value:
                return label.start(), end, value

        prefix = _LANDMARK_PREFIX.search(text)
        if prefix:
            start = prefix.end()
            end = self._field_end(text, start)
            value = self._clean_value(text[start:end])
            if value:
                return prefix.start(), end, value

        suffix = _LANDMARK_SUFFIX.search(text)
        if suffix:
            start, end = suffix.span("value")
            value = self._clean_value(text[start:end])
            if value:
                return start, suffix.end(), value
        return None

    def _field_end(self, text: str, start: int) -> int:
        endings = [
            position
            for position in (
                text.find(",", start),
                text.find(";", start),
                text.find(".", start),
                text.find("!", start),
                text.find("?", start),
            )
            if position >= 0
        ]
        end = min(endings) if endings else len(text)
        pincode_match = _PINCODE.search(text, start, end)
        if pincode_match:
            end = pincode_match.start()
        city_match = self._find_city(text[start:end])
        if city_match:
            end = min(end, start + city_match[0])
        return end

    @staticmethod
    def _clean_value(value: str) -> str | None:
        cleaned = _PIN_LABEL.sub("", value)
        cleaned = _PINCODE.sub("", cleaned)
        cleaned = re.sub(r"[\s,;:.\-]+$", "", cleaned)
        cleaned = re.sub(r"^[\s,;:.\-]+", "", cleaned)
        cleaned = _SPACE.sub(" ", cleaned).strip()
        return cleaned or None

    def _extract_line1(
        self,
        text: str,
        pincode_span: tuple[int, int] | None,
        city_span: tuple[int, int] | None,
        landmark_span: tuple[int, int] | None,
    ) -> str | None:
        address_start = self._find_address_start(text)
        cut_positions = []
        if pincode_span and (
            address_start is None or pincode_span[0] >= address_start
        ):
            cut_positions.append(pincode_span[0])
        if city_span and (address_start is None or city_span[0] >= address_start):
            cut_positions.append(city_span[0])
        if landmark_span and (
            address_start is None or landmark_span[0] >= address_start
        ):
            cut_positions.append(landmark_span[0])
        end = min(cut_positions) if cut_positions else len(text)
        candidate = text[:end]
        if address_start is not None:
            candidate = candidate[address_start:]
        else:
            sentence_parts = [
                part.strip()
                for part in _SENTENCE_BREAK.split(candidate)
                if part.strip()
            ]
            if sentence_parts:
                candidate = sentence_parts[-1]
        candidate = _INTRO_PREFIX.sub("", candidate).strip()
        candidate = _PIN_LABEL.sub("", candidate)
        candidate = re.sub(r"[\s,;:.\-]+$", "", candidate).strip()
        candidate = re.sub(r"^[\s,;:.\-]+", "", candidate).strip()
        if not candidate:
            return None

        has_address_marker = bool(_ADDRESS_MARKER.search(candidate))
        begins_with_number = bool(re.match(r"^\d", candidate))
        begins_with_house_code = bool(_HOUSE_CODE.match(candidate))
        if not (has_address_marker or begins_with_number or begins_with_house_code):
            return None
        return candidate

    @staticmethod
    def _find_address_start(text: str) -> int | None:
        labels = list(_ADDRESS_LABEL_WITH_COLON.finditer(text))
        if labels:
            return labels[-1].end()
        marker = _ADDRESS_MARKER.search(text)
        if marker:
            return marker.start()
        house_code = _HOUSE_CODE.search(text)
        if house_code:
            return house_code.start()
        house_number = re.search(r"(?<!\w)\d{1,5}(?!\d)", text)
        if house_number:
            return house_number.start()
        return None


class AddressAccumulator:
    """Merge fields extracted from any number of customer turns."""

    def __init__(
        self, parser: AddressParser, *, fallback_city: str | None = None
    ) -> None:
        self._parser = parser
        self._fallback_city = fallback_city
        self._fields = AddressFields(
            city=parser._canonical_city(fallback_city)
        )

    @property
    def fields(self) -> AddressFields:
        return self._fields

    def add_turn(self, text: str) -> AddressFields:
        parsed = self._parser.parse(text, fallback_city=self._fallback_city)
        self._fields = AddressFields(
            line1=parsed.line1 or self._fields.line1,
            landmark=parsed.landmark or self._fields.landmark,
            city=parsed.city or self._fields.city,
            pincode=parsed.pincode or self._fields.pincode,
        )
        return self._fields
