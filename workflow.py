"""Persistent, confirmation-first NDR conversation state machine."""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    Unicode,
    create_engine,
    event,
    inspect,
    insert,
    select,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool, StaticPool

from address_parser import AddressFields, AddressParser
from llm_phraser import LiveReplyUnavailable
from pii_guard import PiiMasker
from schema import NdrEvent
from tms_client import TmsClient, TmsClientError


IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc
_STOP = re.compile(r"^\s*(?:stop|unsubscribe|opt\s*out|நிறுத்து|நிறுத்தவும்|बंद\s+करो)\s*[.!]*\s*$", re.I)
_ABUSE = re.compile(
    r"\b(?:idiots?|useless|stupid|shut\s+up|pagal|bekar|बेकार|परेशान\s+मत|"
    r"முட்டாள்|தொல்லை\s+செய்யாதீர்கள்)\b",
    re.IGNORECASE,
)
_DISCOUNT = re.compile(
    r"\b(?:discount|offer|refund|free\s+delivery)\b|छूट|डिस्काउंट|தள்ளுபடி|"
    r"பணம்\s+திரும்ப",
    re.IGNORECASE,
)
_YES = re.compile(
    r"^\s*(?:yes(?:\s*,?\s*(?:correct|that's\s+correct))?|yeah|yep|correct|confirm|"
    r"haan(?:\s+sahi\s+hai)?|han(?:\s+sahi\s+hai)?|ha|sahi\s+hai|bilkul|"
    r"ठीक\s+है|हाँ(?:\s*,?\s*सही\s+है)?|हां(?:\s*,?\s*सही\s+है)?|जी|"
    r"சரி|ஆம்(?:\s*,?\s*சரி)?|ஆமாம்(?:\s*,?\s*சரி)?|ஆமா)\s*[.!🙏]*\s*$",
    re.IGNORECASE,
)
_NO = re.compile(
    r"^\s*(?:no|nope|not\s+correct|change\s+it|nahi|nahin|नहीं|இல்லை)\s*[.!]*\s*$",
    re.IGNORECASE,
)
_DAY_OFFSETS = (
    (2, re.compile(r"\bday\s+after\s+tomorrow\b|\btomorrow\s+after\b|\bparso\b|परसों|परसो|நாளை\s*மறுநாள்|நாளைமறுநாள்", re.I)),
    (1, re.compile(r"\btomorrow\b|\btmrw\b|\bkal\b|\bnext\s+day\b|कल|நாளை", re.I)),
    (0, re.compile(r"\btoday\b|\baaj\b|आज|இன்று", re.I)),
)
_SLOT_PATTERNS = (
    ("morning", re.compile(r"\bmorning\b|\bsubah\b|सुबह|காலை", re.I)),
    ("afternoon", re.compile(r"\bafternoon\b|\bdopahar\b|दोपहर|மதியம்", re.I)),
    ("evening", re.compile(r"\bevening\b|\bshaam\b|शाम|மாலை", re.I)),
)
_DATE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{4})(?!\d)")
_CONFIRMATION_ACTIONS = {"reattempt", "address", "prepaid", "rto"}
_REMINDER_DELAY_BUSINESS_MINUTES = 30


class ConversationStatus(str, Enum):
    ACTIVE = "active"
    ACTION_PENDING = "action_pending"
    RESOLVED = "resolved"
    OPTED_OUT = "opted_out"
    CLOSED = "closed"
    HUMAN_REQUIRED = "human_required"


@dataclass(frozen=True)
class AgentTurn:
    conversation_id: str
    messages: tuple[str, ...]
    action_queued: bool = False
    opted_out: bool = False
    handed_off: bool = False
    retryable: bool = False


@dataclass(frozen=True)
class ConversationRecord:
    id: str
    ndr_id: str
    awb: str
    brand: str
    reason_code: str
    language: str
    city: str
    state: str
    status: ConversationStatus
    state_data: Mapping[str, Any]
    opted_out: bool
    requires_human: bool
    stop_ack_sent: bool
    action_sequence: int
    version: int
    tms_key_ciphertext: str | None = field(repr=False)
    created_at: datetime
    reminder_due_at: datetime | None
    reminder_sent_at: datetime | None


@dataclass(frozen=True)
class OutboxRecord:
    id: str
    conversation_id: str
    awb: str
    action_type: str
    payload: Mapping[str, Any]
    idempotency_key: str
    attempt_count: int


@dataclass(frozen=True)
class OutboxResult:
    id: str
    action_type: str
    status: str
    retryable: bool = False


class ConversationOptedOut(RuntimeError):
    """Raised when a concurrent STOP invalidates a turn before it is saved."""


class ConversationTurnConflict(RuntimeError):
    """Raised when a competing customer turn changes the conversation first."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def add_business_minutes(value: datetime, minutes: int) -> datetime:
    if minutes < 0:
        raise ValueError("minutes cannot be negative")
    local = _as_utc(value).astimezone(IST)
    remaining = float(minutes)
    while remaining:
        if local.hour < 8:
            local = local.replace(hour=8, minute=0, second=0, microsecond=0)
        elif local.hour >= 21:
            local = (local + timedelta(days=1)).replace(
                hour=8, minute=0, second=0, microsecond=0
            )
        close = local.replace(hour=21, minute=0, second=0, microsecond=0)
        available = (close - local).total_seconds() / 60
        if remaining <= available:
            local += timedelta(minutes=remaining)
            remaining = 0
        else:
            remaining -= available
            local = (local + timedelta(days=1)).replace(
                hour=8, minute=0, second=0, microsecond=0
            )
    return local.astimezone(UTC)


def is_business_hours(value: datetime | None = None) -> bool:
    local = _utcnow().astimezone(IST) if value is None else _as_utc(value).astimezone(IST)
    return 8 <= local.hour < 21


def _jsonable(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    return value


def _lock_rows(statement, table: Table, dialect_name: str, *, skip_locked: bool = False):
    if dialect_name == "mssql":
        hints = ["UPDLOCK", "ROWLOCK"]
        if skip_locked:
            hints.append("READPAST")
        return statement.with_hint(
            table, f"WITH ({', '.join(hints)})", dialect_name="mssql"
        )
    return statement.with_for_update(skip_locked=skip_locked)


def _language(value: str | None) -> str:
    normalized = (value or "").strip().lower()
    if normalized in {"en", "hi", "hinglish", "ta"}:
        return normalized
    if normalized in {"tamil", "tam"}:
        return "ta"
    if normalized in {"hindi"}:
        return "hi"
    return "en"


def _templates(language: str) -> Mapping[str, str]:
    return {
        "en": {
            "unreachable": "We couldn't deliver your {brand} order. What day and delivery slot work for you: morning, afternoon, or evening? We can arrange a re-attempt within the next 3 days.",
            "address": "We couldn't locate the delivery address. Please send your house/flat and street, a nearby landmark, city, and 6-digit pincode.",
            "prepaid": "Cash wasn't available at delivery. Would you like to switch this order to prepaid? We never offer discounts or refunds here.",
            "refused": "The delivery was marked refused. Do you want us to return this shipment? Reply yes to confirm, or tell us if you'd like another delivery attempt.",
            "address_missing": "Please share your {fields} so I can check the updated address.",
            "pincode_bad": "I couldn't verify that pincode as serviceable. Please check it or share a different 6-digit pincode.",
            "pincode_check_failed": "I can't verify serviceability right now. Please try again shortly or ask our operations team for help.",
            "invalid_slot": "Please choose morning, afternoon, or evening, and a valid day from today through the next 3 days (not Sunday).",
            "need_day": "Which day works: today, tomorrow, or the day after tomorrow? Please also choose morning, afternoon, or evening.",
            "need_slot": "Which delivery slot works: morning, afternoon, or evening?",
            "confirm_reattempt": "Please confirm: schedule delivery for {date}, {slot}. Reply YES to confirm or NO to change it.",
            "confirm_address": "Please confirm this corrected address: {summary}. Reply YES to update it or NO to change it.",
            "confirm_prepaid": "Please confirm switching this shipment to prepaid. Reply YES to confirm or NO to cancel.",
            "confirm_rto": "Please confirm that you do not want this shipment and want it returned. Reply YES to confirm or NO to keep discussing delivery.",
            "done": "Confirmed. I've sent this update to the delivery system.",
            "no_change": "No changes made. Tell me the correct delivery details and I'll update the proposal.",
            "discount": "I can't offer discounts, refunds, or free delivery. I can help arrange another attempt, update the address, or return the shipment.",
            "abuse": "I'm sorry this has been frustrating. I'll stop the automated conversation and ask our operations team to review it.",
            "redirect": "I can help with this delivery. Would you like to reschedule it, correct the address, switch to prepaid, or return it?",
            "stop": "You are opted out and won't receive further delivery messages. If an update was already being sent, our operations team will review it.",
            "pending": "Your confirmed request is being sent to the delivery system. I'll only confirm once it succeeds.",
            "reminder": "A quick reminder about your {brand} delivery. Reply here if you'd still like help with the delivery.",
            "not_found": "I couldn't find that conversation. Please check the link or contact operations.",
        },
        "hinglish": {
            "unreachable": "Aapka {brand} order deliver nahi ho paya. Kaunsa din aur slot theek rahega—morning, afternoon ya evening? Agle 3 din mein re-attempt ho sakta hai.",
            "address": "Delivery address nahi mila. Ghar/flat aur street, paas ka landmark, city aur 6-digit pincode bhejiye.",
            "prepaid": "Delivery par cash available nahi tha. Kya aap is order ko prepaid karna chahenge? Hum discount ya refund offer nahi karte.",
            "refused": "Delivery refused mark hui hai. Kya aap parcel return karwana chahte hain? Confirm karne ke liye YES, ya delivery attempt ke liye bataiye.",
            "address_missing": "Updated address check karne ke liye {fields} bhejiye.",
            "pincode_bad": "Yeh pincode serviceable confirm nahi hua. Please check karein ya dusra 6-digit pincode bhejein.",
            "pincode_check_failed": "Abhi serviceability check nahi ho pa raha. Thodi der baad try karein ya Ops team se baat karein.",
            "invalid_slot": "Morning, afternoon ya evening aur aaj se agle 3 din ke andar ka din choose karein (Sunday nahi).",
            "need_day": "Kaunsa din theek rahega—aaj, kal ya parso? Morning, afternoon ya evening bhi batayein.",
            "need_slot": "Kaunsa slot chahiye—morning, afternoon ya evening?",
            "confirm_reattempt": "Confirm karein: {date}, {slot} delivery schedule karein? Confirm ke liye YES, badalne ke liye NO.",
            "confirm_address": "Corrected address confirm karein: {summary}. Update ke liye YES, badalne ke liye NO.",
            "confirm_prepaid": "Prepaid switch confirm karein? Confirm ke liye YES, cancel ke liye NO.",
            "confirm_rto": "Confirm karein ki aap order nahi chahte aur return karwana hai? YES ya NO reply karein.",
            "done": "Confirm ho gaya. Update delivery system ko bhej diya hai.",
            "no_change": "Koi change nahi hua. Sahi details bhejiye, main proposal update karunga.",
            "discount": "Main discount, refund ya free delivery offer nahi kar sakta. Re-attempt, address update, ya return mein madad kar sakta hoon.",
            "abuse": "Samajh sakta hoon yeh frustrating hai. Automated chat yahin rok raha hoon aur Ops team ko review ke liye bhej raha hoon.",
            "redirect": "Main delivery mein help kar sakta hoon. Reschedule, address correct, prepaid, ya return—kya chahiye?",
            "stop": "Aap opt out ho gaye hain; aage delivery messages nahi bhejenge. Koi update already send ho raha ho to Ops team review karegi.",
            "pending": "Aapka confirmed request delivery system ko bhej rahe hain. Success hone par hi confirm karenge.",
            "reminder": "Aapke {brand} delivery ke baare mein ek reminder. Madad chahiye to yahin reply karein.",
            "not_found": "Yeh conversation nahi mili. Link check karein ya Ops team se contact karein.",
        },
        "hi": {
            "unreachable": "आपका {brand} ऑर्डर डिलीवर नहीं हो पाया। कौन-सा दिन और स्लॉट ठीक रहेगा—सुबह, दोपहर या शाम? अगले 3 दिनों में दोबारा डिलीवरी हो सकती है।",
            "address": "डिलीवरी का पता नहीं मिला। कृपया घर/फ्लैट और सड़क, पास का लैंडमार्क, शहर और 6 अंकों का पिनकोड भेजें।",
            "prepaid": "डिलीवरी के समय नकद उपलब्ध नहीं था। क्या आप इस ऑर्डर को प्रीपेड करना चाहेंगे? हम छूट या रिफंड नहीं देते।",
            "refused": "डिलीवरी अस्वीकार की गई है। क्या आप पार्सल वापस करवाना चाहते हैं? पुष्टि के लिए YES लिखें या डिलीवरी प्रयास के लिए बताएं।",
            "address_missing": "पता जाँचने के लिए कृपया {fields} भेजें।",
            "pincode_bad": "यह पिनकोड सेवा योग्य नहीं है। कृपया जाँचें या दूसरा 6 अंकों का पिनकोड भेजें।",
            "pincode_check_failed": "अभी पिनकोड की सेवा जाँच नहीं हो पा रही। थोड़ी देर बाद कोशिश करें या Ops टीम से संपर्क करें।",
            "invalid_slot": "आज से अगले 3 दिनों में कोई दिन और सुबह, दोपहर या शाम चुनें (रविवार नहीं)।",
            "need_day": "कौन-सा दिन ठीक रहेगा—आज, कल या परसों? सुबह, दोपहर या शाम भी बताएं।",
            "need_slot": "कौन-सा स्लॉट ठीक रहेगा—सुबह, दोपहर या शाम?",
            "confirm_reattempt": "पुष्टि करें: {date}, {slot} डिलीवरी रखें? हाँ के लिए YES, बदलने के लिए NO लिखें।",
            "confirm_address": "सही किया हुआ पता पुष्टि करें: {summary}. अपडेट के लिए YES, बदलने के लिए NO लिखें।",
            "confirm_prepaid": "प्रीपेड करने की पुष्टि करें? YES लिखें या रद्द करने के लिए NO लिखें।",
            "confirm_rto": "पुष्टि करें कि आप यह ऑर्डर नहीं चाहते और इसे वापस करना है? YES या NO लिखें।",
            "done": "पुष्टि हो गई। अपडेट डिलीवरी सिस्टम को भेज दिया है।",
            "no_change": "कोई बदलाव नहीं किया। सही जानकारी भेजें, मैं प्रस्ताव बदल दूँगा।",
            "discount": "मैं छूट, रिफंड या मुफ्त डिलीवरी नहीं दे सकता। मैं दोबारा डिलीवरी, पता सुधारने या वापसी में मदद कर सकता हूँ।",
            "abuse": "मुझे खेद है कि यह परेशान करने वाला रहा। स्वचालित बातचीत रोककर Ops टीम से समीक्षा करवाऊँगा।",
            "redirect": "मैं डिलीवरी में मदद कर सकता हूँ। समय बदलना, पता सुधारना, प्रीपेड या वापसी—क्या चाहिए?",
            "stop": "आपने opt out कर दिया है; आगे डिलीवरी संदेश नहीं भेजेंगे। कोई अपडेट पहले से भेजा जा रहा हो तो Ops टीम समीक्षा करेगी।",
            "pending": "आपका अनुरोध डिलीवरी सिस्टम को भेजा जा रहा है। सफल होने पर ही पुष्टि करेंगे।",
            "reminder": "आपके {brand} ऑर्डर की डिलीवरी के लिए एक याद दिलाना। मदद चाहिए तो यहीं जवाब दें।",
            "not_found": "यह बातचीत नहीं मिली। लिंक जाँचें या Ops टीम से संपर्क करें।",
        },
        "ta": {
            "unreachable": "உங்கள் {brand} ஆர்டரை வழங்க முடியவில்லை. எந்த நாள், எந்த நேரம் வசதி—காலை, மதியம் அல்லது மாலை? அடுத்த 3 நாட்களுக்குள் மீண்டும் வழங்கலாம்.",
            "address": "வழங்கும் முகவரியைக் கண்டுபிடிக்க முடியவில்லை. வீடு/தெரு, அருகிலுள்ள அடையாளம், நகரம், 6 இலக்க அஞ்சல் குறியீட்டை அனுப்புங்கள்.",
            "prepaid": "வழங்கும்போது பணம் இல்லை. இந்த ஆர்டரை முன்பணம் செலுத்தும் முறைக்கு மாற்ற விரும்புகிறீர்களா? தள்ளுபடி அல்லது பணத்திருப்பம் வழங்க முடியாது.",
            "refused": "வழங்கல் மறுக்கப்பட்டது எனக் குறிக்கப்பட்டுள்ளது. பார்சலைத் திருப்பி அனுப்ப வேண்டுமா? உறுதிப்படுத்த YES எனப் பதிலளிக்கவும்.",
            "address_missing": "முகவரியைச் சரிபார்க்க {fields} அனுப்புங்கள்.",
            "pincode_bad": "இந்த அஞ்சல் குறியீட்டில் சேவை கிடைப்பதை உறுதிப்படுத்த முடியவில்லை. சரிபார்த்து வேறு 6 இலக்க குறியீட்டை அனுப்புங்கள்.",
            "pincode_check_failed": "இப்போது சேவை கிடைப்பதைச் சரிபார்க்க முடியவில்லை. சிறிது நேரம் கழித்து முயற்சிக்கவும் அல்லது Ops குழுவைத் தொடர்பு கொள்ளவும்.",
            "invalid_slot": "இன்றிலிருந்து அடுத்த 3 நாட்களில் ஒரு நாளையும் காலை, மதியம் அல்லது மாலை நேரத்தையும் தேர்வு செய்யுங்கள் (ஞாயிறு வேண்டாம்).",
            "need_day": "எந்த நாள் வசதி—இன்று, நாளை அல்லது நாளை மறுநாள்? காலை, மதியம் அல்லது மாலையையும் தேர்வு செய்யுங்கள்.",
            "need_slot": "எந்த நேரம் வசதி—காலை, மதியம் அல்லது மாலை?",
            "confirm_reattempt": "{date}, {slot} வழங்கலை உறுதிப்படுத்தவும். உறுதிக்கு YES, மாற்ற NO எனப் பதிலளிக்கவும்.",
            "confirm_address": "திருத்திய முகவரியை உறுதிப்படுத்தவும்: {summary}. புதுப்பிக்க YES, மாற்ற NO எனப் பதிலளிக்கவும்.",
            "confirm_prepaid": "முன்பணம் முறைக்கு மாற்றுவதை உறுதிப்படுத்தவும். YES அல்லது NO எனப் பதிலளிக்கவும்.",
            "confirm_rto": "இந்த ஆர்டர் வேண்டாம், திருப்பி அனுப்ப வேண்டும் என்பதை உறுதிப்படுத்தவும். YES அல்லது NO எனப் பதிலளிக்கவும்.",
            "done": "உறுதிப்படுத்தப்பட்டது. புதுப்பிப்பை விநியோக அமைப்புக்கு அனுப்பிவிட்டோம்.",
            "no_change": "மாற்றம் செய்யவில்லை. சரியான விவரங்களை அனுப்புங்கள்.",
            "discount": "தள்ளுபடி, பணத்திருப்பம் அல்லது இலவச விநியோகம் வழங்க முடியாது. மீண்டும் வழங்கல், முகவரி திருத்தம் அல்லது திருப்பி அனுப்ப உதவலாம்.",
            "abuse": "இது உங்களுக்கு சிரமமாக இருந்ததற்கு வருந்துகிறேன். தானியங்கி உரையாடலை நிறுத்தி Ops குழுவிடம் அனுப்புகிறேன்.",
            "redirect": "இந்த விநியோகத்தில் உதவ முடியும். நேரம் மாற்றம், முகவரி திருத்தம், முன்பணம் அல்லது திருப்பி அனுப்புதல்—எது வேண்டும்?",
            "stop": "நீங்கள் விலகியுள்ளீர்கள்; இனி விநியோகச் செய்திகள் அனுப்பமாட்டோம். ஏற்கனவே அனுப்பப்படும் புதுப்பிப்பு இருந்தால் Ops குழு கவனிக்கும்.",
            "pending": "உங்கள் உறுதிப்படுத்திய கோரிக்கையை விநியோக அமைப்புக்கு அனுப்புகிறோம். வெற்றியடைந்த பிறகே உறுதி செய்வோம்.",
            "reminder": "உங்கள் {brand} டெலிவரி குறித்து நினைவூட்டல். உதவி தேவைப்பட்டால் இங்கே பதிலளிக்கவும்.",
            "not_found": "இந்த உரையாடலைக் கண்டுபிடிக்க முடியவில்லை. இணைப்பைச் சரிபார்க்கவும் அல்லது Ops குழுவைத் தொடர்பு கொள்ளவும்.",
        },
    }[_language(language)]


def action_completion_message(language: str) -> str:
    return _templates(language)["done"]


def _parse_reattempt_date(text: str, today: date) -> date | None:
    match = _DATE.search(text)
    if match:
        raw = match.group(1)
        try:
            if "-" in raw and raw[:4].isdigit():
                return date.fromisoformat(raw)
            day, month, year = re.split(r"[/-]", raw)
            return date(int(year), int(month), int(day))
        except ValueError:
            return None
    for offset, pattern in _DAY_OFFSETS:
        if pattern.search(text):
            return today + timedelta(days=offset)
    return None


def _parse_slot(text: str) -> str | None:
    matches = [slot for slot, pattern in _SLOT_PATTERNS if pattern.search(text)]
    return matches[0] if len(matches) == 1 else None


def _is_stop(text: str) -> bool:
    return bool(_STOP.fullmatch(text))


def _is_yes(text: str) -> bool:
    return bool(_YES.fullmatch(text))


def _is_no(text: str) -> bool:
    return bool(_NO.fullmatch(text))


def _address_from_state(value: Mapping[str, Any]) -> AddressFields:
    return AddressFields(
        line1=value.get("line1"),
        landmark=value.get("landmark"),
        city=value.get("city"),
        pincode=value.get("pincode"),
    )


def _merge_address(existing: AddressFields, incoming: AddressFields) -> AddressFields:
    return AddressFields(
        line1=incoming.line1 or existing.line1,
        landmark=incoming.landmark or existing.landmark,
        city=incoming.city or existing.city,
        pincode=incoming.pincode or existing.pincode,
    )


class WorkflowStore:
    """SQLAlchemy-backed conversation and transactional outbox store.

    SQLite is suitable for local tests. Set DATABASE_URL to an Azure SQL
    Database URL for a deployed instance.
    """

    def __init__(self, database_url: str | None = None):
        database_url = database_url or os.environ.get(
            "DATABASE_URL", "sqlite:///./dellivery_dev.sqlite3"
        )
        connect_args: dict[str, Any] = {}
        engine_options: dict[str, Any] = {}
        if database_url.startswith("sqlite"):
            connect_args["check_same_thread"] = False
            if database_url in {"sqlite://", "sqlite:///:memory:"}:
                engine_options["poolclass"] = StaticPool
        elif database_url.startswith("mssql+"):
            from mssql_python import pooling

            pooling(enabled=False)
            engine_options["poolclass"] = NullPool
        self.engine: Engine = create_engine(
            database_url,
            connect_args=connect_args,
            pool_pre_ping=True,
            **engine_options,
        )
        self._metadata = MetaData()
        self._conversations = Table(
            "conversations",
            self._metadata,
            Column("id", String(36), primary_key=True),
            Column("ndr_id", String(128), nullable=False, unique=True),
            Column("awb", String(128), nullable=False, index=True),
            Column("brand", String(256), nullable=False),
            Column("reason_code", String(64), nullable=False),
            Column("language", String(16), nullable=False),
            Column("city", String(128), nullable=False),
            Column("state", String(64), nullable=False),
            Column("status", String(32), nullable=False),
            Column("state_data", JSON, nullable=False),
            Column("opted_out", Boolean, nullable=False, default=False),
            Column("requires_human", Boolean, nullable=False, default=False),
            Column("stop_ack_sent", Boolean, nullable=False, default=False),
            Column("action_sequence", Integer, nullable=False, default=0),
            Column("version", Integer, nullable=False, default=0),
            Column("tms_key_ciphertext", Text),
            Column("reminder_due_at", DateTime(timezone=True)),
            Column("reminder_sent_at", DateTime(timezone=True)),
            Column("created_at", DateTime(timezone=True), nullable=False),
            Column("updated_at", DateTime(timezone=True), nullable=False),
        )
        self._messages = Table(
            "messages",
            self._metadata,
            Column("id", String(36), primary_key=True),
            Column(
                "conversation_id",
                String(36),
                ForeignKey("conversations.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            Column("direction", String(16), nullable=False),
            Column("text", Unicode(), nullable=False),
            Column("created_at", DateTime(timezone=True), nullable=False),
        )
        self._timeline = Table(
            "shipment_timeline",
            self._metadata,
            Column("id", Integer, primary_key=True, autoincrement=True),
            Column(
                "conversation_id",
                String(36),
                ForeignKey("conversations.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            Column("event", String(64), nullable=False),
            Column("details", JSON, nullable=False),
            Column("created_at", DateTime(timezone=True), nullable=False),
        )
        self._outbox = Table(
            "tms_outbox",
            self._metadata,
            Column("id", String(36), primary_key=True),
            Column(
                "conversation_id",
                String(36),
                ForeignKey("conversations.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            Column("awb", String(128), nullable=False),
            Column("action_type", String(32), nullable=False),
            Column("payload", JSON, nullable=False),
            Column("idempotency_key", String(64), nullable=False, unique=True),
            Column("status", String(16), nullable=False, index=True),
            Column("attempt_count", Integer, nullable=False, default=0),
            Column("available_at", DateTime(timezone=True), nullable=False),
            Column("lease_until", DateTime(timezone=True)),
            Column("last_error_code", String(64)),
            Column("created_at", DateTime(timezone=True), nullable=False),
            Column("updated_at", DateTime(timezone=True), nullable=False),
        )
        self._integration_state = Table(
            "integration_state",
            self._metadata,
            Column("key", String(64), primary_key=True),
            Column("value", Integer, nullable=False),
            Column("updated_at", DateTime(timezone=True), nullable=False),
        )
        Index(
            "ix_tms_outbox_ready",
            self._outbox.c.status,
            self._outbox.c.available_at,
        )
        if self.engine.dialect.name == "sqlite":
            @event.listens_for(self.engine, "connect")
            def _enable_sqlite_foreign_keys(connection, _record):
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA busy_timeout=5000")
                cursor.close()
        self._metadata.create_all(self.engine)
        conversation_columns = {
            column["name"]
            for column in inspect(self.engine).get_columns("conversations")
        }
        timestamp_type = DateTime(timezone=True).compile(dialect=self.engine.dialect)
        migrations = {
            "tms_key_ciphertext": "TEXT",
            "reminder_due_at": str(timestamp_type),
            "reminder_sent_at": str(timestamp_type),
        }
        for column_name, column_type in migrations.items():
            if column_name in conversation_columns:
                continue
            with self.engine.begin() as connection:
                connection.exec_driver_sql(
                    f"ALTER TABLE conversations ADD COLUMN {column_name} {column_type}"
                )
        if self.engine.dialect.name == "mssql":
            message_text_column = next(
                (
                    column
                    for column in inspect(self.engine).get_columns("messages")
                    if column["name"] == "text"
                ),
                None,
            )
            if (
                message_text_column is not None
                and "type" in message_text_column
                and not isinstance(message_text_column["type"], Unicode)
            ):
                unicode_type = Unicode().compile(dialect=self.engine.dialect)
                with self.engine.begin() as connection:
                    connection.exec_driver_sql(
                        f"ALTER TABLE messages ADD text_unicode {unicode_type} NULL"
                    )
                    connection.exec_driver_sql(
                        "UPDATE messages SET text_unicode = CONVERT(NVARCHAR(max), text)"
                    )
                    connection.exec_driver_sql(
                        "ALTER TABLE messages DROP COLUMN text"
                    )
                    connection.exec_driver_sql(
                        f"ALTER TABLE messages ADD text {unicode_type} NULL"
                    )
                    connection.exec_driver_sql(
                        "UPDATE messages SET text = text_unicode"
                    )
                    connection.exec_driver_sql(
                        f"ALTER TABLE messages ALTER COLUMN text {unicode_type} NOT NULL"
                    )
                    connection.exec_driver_sql(
                        "ALTER TABLE messages DROP COLUMN text_unicode"
                    )

    def close(self) -> None:
        self.engine.dispose()

    def create_conversation(
        self,
        ndr: NdrEvent,
        language: str,
        initial_message: str,
        initial_state: str,
        city: str,
        tms_key_ciphertext: str | None = None,
    ) -> tuple[ConversationRecord, bool]:
        existing = self._find_by_ndr_id(ndr.ndr_id)
        if existing:
            return existing, False
        now = _utcnow()
        conversation_id = str(uuid.uuid4())
        values = {
            "id": conversation_id,
            "ndr_id": ndr.ndr_id,
            "awb": ndr.awb,
            "brand": ndr.brand,
            "reason_code": ndr.reason_code,
            "language": _language(language),
            "city": city,
            "state": initial_state,
            "status": ConversationStatus.ACTIVE.value,
            "state_data": {},
            "opted_out": False,
            "requires_human": False,
            "stop_ack_sent": False,
            "action_sequence": 0,
            "version": 0,
            "tms_key_ciphertext": tms_key_ciphertext,
            "reminder_due_at": add_business_minutes(
                now, _REMINDER_DELAY_BUSINESS_MINUTES
            ),
            "reminder_sent_at": None,
            "created_at": now,
            "updated_at": now,
        }
        try:
            with self.engine.begin() as connection:
                connection.execute(insert(self._conversations).values(**values))
                connection.execute(
                    insert(self._messages).values(
                        id=str(uuid.uuid4()),
                        conversation_id=conversation_id,
                        direction="agent",
                        text=initial_message,
                        created_at=now,
                    )
                )
                self._add_timeline(
                    connection,
                    conversation_id,
                    "ndr_received",
                    {"reason_code": ndr.reason_code},
                    now,
                )
                self._add_timeline(
                    connection,
                    conversation_id,
                    "conversation_started",
                    {"language": _language(language)},
                    now,
                )
        except IntegrityError:
            existing = self._find_by_ndr_id(ndr.ndr_id)
            if existing:
                return existing, False
            raise
        return self.get_conversation(conversation_id), True

    def _find_by_ndr_id(self, ndr_id: str) -> ConversationRecord | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(self._conversations).where(
                    self._conversations.c.ndr_id == ndr_id
                )
            ).mappings().first()
        return self._conversation_record(row) if row else None

    @staticmethod
    def _conversation_record(row: Mapping[str, Any]) -> ConversationRecord:
        return ConversationRecord(
            id=row["id"],
            ndr_id=row["ndr_id"],
            awb=row["awb"],
            brand=row["brand"],
            reason_code=row["reason_code"],
            language=row["language"],
            city=row["city"],
            state=row["state"],
            status=ConversationStatus(row["status"]),
            state_data=row["state_data"] or {},
            opted_out=bool(row["opted_out"]),
            requires_human=bool(row["requires_human"]),
            stop_ack_sent=bool(row["stop_ack_sent"]),
            action_sequence=int(row["action_sequence"]),
            version=int(row["version"]),
            tms_key_ciphertext=row["tms_key_ciphertext"],
            created_at=row["created_at"],
            reminder_due_at=row["reminder_due_at"],
            reminder_sent_at=row["reminder_sent_at"],
        )

    def get_conversation(self, conversation_id: str) -> ConversationRecord:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(self._conversations).where(
                    self._conversations.c.id == conversation_id
                )
            ).mappings().first()
        if not row:
            raise KeyError("conversation not found")
        return self._conversation_record(row)

    def apply_turn(
        self,
        conversation_id: str,
        customer_text: str,
        *,
        state: str,
        status: ConversationStatus,
        state_data: Mapping[str, Any],
        replies: tuple[str, ...],
        events: tuple[tuple[str, Mapping[str, Any]], ...] = (),
        action: tuple[str, Mapping[str, Any]] | None = None,
        requires_human: bool | None = None,
        expected_version: int | None = None,
    ) -> bool:
        now = _utcnow()
        with self.engine.begin() as connection:
            row = connection.execute(
                _lock_rows(
                    select(self._conversations).where(
                        self._conversations.c.id == conversation_id
                    ),
                    self._conversations,
                    self.engine.dialect.name,
                )
            ).mappings().first()
            if not row:
                raise KeyError("conversation not found")
            if row["opted_out"]:
                raise ConversationOptedOut("conversation opted out during turn")
            if expected_version is not None and int(row["version"]) != expected_version:
                raise ConversationTurnConflict("conversation changed during turn")
            connection.execute(
                insert(self._messages).values(
                    id=str(uuid.uuid4()),
                    conversation_id=conversation_id,
                    direction="customer",
                    text=customer_text,
                    created_at=now,
                )
            )
            reply_created_at = now
            for reply in replies:
                reply_created_at += timedelta(milliseconds=5)
                connection.execute(
                    insert(self._messages).values(
                        id=str(uuid.uuid4()),
                        conversation_id=conversation_id,
                        direction="agent",
                        text=reply,
                        created_at=reply_created_at,
                    )
                )
            for event_name, details in events:
                self._add_timeline(
                    connection, conversation_id, event_name, details, now
                )
            action_sequence = int(row["action_sequence"])
            if action is not None:
                action_type, payload = action
                action_sequence += 1
                self._insert_outbox(
                    connection,
                    conversation_id,
                    row["awb"],
                    action_type,
                    payload,
                    action_sequence,
                    now,
                )
                self._add_timeline(
                    connection,
                    conversation_id,
                    "customer_confirmed_action",
                    {"action_type": action_type},
                    now,
                )
                self._add_timeline(
                    connection,
                    conversation_id,
                    "tms_write_queued",
                    {"action_type": action_type},
                    now,
                )
            changes: dict[str, Any] = {
                "state": state,
                "status": status.value,
                "state_data": _jsonable(state_data),
                "action_sequence": action_sequence,
                "version": int(row["version"]) + 1,
                "updated_at": now,
            }
            if requires_human is not None:
                changes["requires_human"] = requires_human
            connection.execute(
                update(self._conversations)
                .where(self._conversations.c.id == conversation_id)
                .values(**changes)
            )
        return True

    def record_opt_out(
        self, conversation_id: str, customer_text: str, acknowledgement: str
    ) -> tuple[bool, bool, bool]:
        now = _utcnow()
        with self.engine.begin() as connection:
            row = connection.execute(
                _lock_rows(
                    select(self._conversations).where(
                        self._conversations.c.id == conversation_id
                    ),
                    self._conversations,
                    self.engine.dialect.name,
                )
            ).mappings().first()
            if not row:
                raise KeyError("conversation not found")
            if row["opted_out"]:
                pending_opt_out = connection.execute(
                    select(self._outbox.c.id).where(
                        self._outbox.c.conversation_id == conversation_id,
                        self._outbox.c.action_type == "opt_out",
                        self._outbox.c.status.in_(("pending", "in_flight")),
                    ).limit(1)
                ).first()
                return (
                    False,
                    bool(row["requires_human"]),
                    pending_opt_out is not None,
                )
            connection.execute(
                insert(self._messages).values(
                    id=str(uuid.uuid4()),
                    conversation_id=conversation_id,
                    direction="customer",
                    text=customer_text,
                    created_at=now,
                )
            )

            pending = connection.execute(
                select(self._outbox).where(
                    self._outbox.c.conversation_id == conversation_id,
                    self._outbox.c.status == "pending",
                    self._outbox.c.action_type != "opt_out",
                )
            ).mappings().all()
            for action_row in pending:
                connection.execute(
                    update(self._outbox)
                    .where(self._outbox.c.id == action_row["id"])
                    .values(status="cancelled", updated_at=now)
                )
                self._add_timeline(
                    connection,
                    conversation_id,
                    "pending_action_cancelled_for_opt_out",
                    {"action_type": action_row["action_type"]},
                    now,
                )

            inflight = connection.execute(
                select(self._outbox.c.id, self._outbox.c.action_type).where(
                    self._outbox.c.conversation_id == conversation_id,
                    self._outbox.c.status == "in_flight",
                    self._outbox.c.action_type != "opt_out",
                )
            ).mappings().all()
            requires_human = bool(inflight) or bool(row["requires_human"])
            if inflight:
                self._add_timeline(
                    connection,
                    conversation_id,
                    "stop_during_inflight_write",
                    {"action_types": [item["action_type"] for item in inflight]},
                    now,
                )
                self._add_timeline(
                    connection,
                    conversation_id,
                    "ops_cancellation_required",
                    {"reason": "customer_opted_out_during_write"},
                    now,
                )
            connection.execute(
                insert(self._messages).values(
                    id=str(uuid.uuid4()),
                    conversation_id=conversation_id,
                    direction="agent",
                    text=acknowledgement,
                    created_at=now + timedelta(milliseconds=5),
                )
            )
            self._add_timeline(
                connection, conversation_id, "customer_opted_out", {}, now
            )
            self._insert_outbox(
                connection,
                conversation_id,
                row["awb"],
                "opt_out",
                {},
                int(row["action_sequence"]) + 1,
                now,
            )
            self._add_timeline(
                connection,
                conversation_id,
                "tms_write_queued",
                {"action_type": "opt_out"},
                now,
            )
            connection.execute(
                update(self._conversations)
                .where(self._conversations.c.id == conversation_id)
                .values(
                    opted_out=True,
                    stop_ack_sent=True,
                    requires_human=requires_human,
                    state="opted_out",
                    status=ConversationStatus.OPTED_OUT.value,
                    action_sequence=int(row["action_sequence"]) + 1,
                    version=int(row["version"]) + 1,
                    updated_at=now,
                )
            )
        return True, requires_human, False

    def _insert_outbox(
        self,
        connection,
        conversation_id: str,
        awb: str,
        action_type: str,
        payload: Mapping[str, Any],
        action_sequence: int,
        now: datetime,
    ) -> str:
        outbox_id = str(uuid.uuid4())
        idempotency_key = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"dellivery:{conversation_id}:{action_sequence}:{action_type}",
            )
        )
        connection.execute(
            insert(self._outbox).values(
                id=outbox_id,
                conversation_id=conversation_id,
                awb=awb,
                action_type=action_type,
                payload=_jsonable(payload),
                idempotency_key=idempotency_key,
                status="pending",
                attempt_count=0,
                available_at=now,
                lease_until=None,
                last_error_code=None,
                created_at=now,
                updated_at=now,
            )
        )
        return outbox_id

    def _add_timeline(self, connection, conversation_id, event_name, details, now) -> None:
        connection.execute(
            insert(self._timeline).values(
                conversation_id=conversation_id,
                event=event_name,
                details=_jsonable(details),
                created_at=now,
            )
        )

    def timeline(self, conversation_id: str) -> list[Mapping[str, Any]]:
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(self._timeline)
                .where(self._timeline.c.conversation_id == conversation_id)
                .order_by(self._timeline.c.id)
            ).mappings().all()
        return [
            {
                "event": row["event"],
                "details": row["details"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def messages(self, conversation_id: str) -> list[Mapping[str, Any]]:
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(self._messages)
                .where(self._messages.c.conversation_id == conversation_id)
                .order_by(self._messages.c.created_at, self._messages.c.id)
            ).mappings().all()
        return [
            {
                "direction": row["direction"],
                "text": row["text"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def list_ops_conversations(
        self,
        *,
        status: str | None = None,
        language: str | None = None,
        reason_code: str | None = None,
        requires_human: bool | None = None,
        search: str | None = None,
        limit: int = 100,
    ) -> list[Mapping[str, Any]]:
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        statement = select(
            self._conversations.c.id,
            self._conversations.c.awb,
            self._conversations.c.brand,
            self._conversations.c.reason_code,
            self._conversations.c.language,
            self._conversations.c.city,
            self._conversations.c.status,
            self._conversations.c.requires_human,
            self._conversations.c.opted_out,
            self._conversations.c.created_at,
            self._conversations.c.updated_at,
        )
        if status:
            statement = statement.where(self._conversations.c.status == status)
        if language:
            statement = statement.where(self._conversations.c.language == language)
        if reason_code:
            statement = statement.where(
                self._conversations.c.reason_code == reason_code
            )
        if requires_human is not None:
            statement = statement.where(
                self._conversations.c.requires_human == requires_human
            )
        if search:
            needle = f"%{search.strip()}%"
            statement = statement.where(
                self._conversations.c.awb.ilike(needle)
                | self._conversations.c.brand.ilike(needle)
            )
        statement = statement.order_by(
            self._conversations.c.created_at.desc()
        ).limit(limit)
        with self.engine.connect() as connection:
            rows = connection.execute(statement).mappings().all()
        return [
            {
                **dict(row),
                "status": row["status"],
                "requires_human": bool(row["requires_human"]),
                "opted_out": bool(row["opted_out"]),
            }
            for row in rows
        ]

    def record_chat_link_issued(self, conversation_id: str) -> None:
        now = _utcnow()
        with self.engine.begin() as connection:
            row = connection.execute(
                select(self._conversations.c.opted_out).where(
                    self._conversations.c.id == conversation_id
                )
            ).first()
            if not row:
                raise KeyError("conversation not found")
            if row._mapping["opted_out"]:
                raise PermissionError("customer opted out")
            self._add_timeline(
                connection,
                conversation_id,
                "customer_chat_link_issued",
                {},
                now,
            )

    def take_over_conversation(self, conversation_id: str) -> ConversationRecord:
        now = _utcnow()
        with self.engine.begin() as connection:
            row = connection.execute(
                _lock_rows(
                    select(self._conversations).where(
                        self._conversations.c.id == conversation_id
                    ),
                    self._conversations,
                    self.engine.dialect.name,
                )
            ).mappings().first()
            if not row:
                raise KeyError("conversation not found")
            status = (
                ConversationStatus.OPTED_OUT.value
                if row["opted_out"]
                else ConversationStatus.HUMAN_REQUIRED.value
            )
            connection.execute(
                update(self._conversations)
                .where(self._conversations.c.id == conversation_id)
                .values(
                    requires_human=True,
                    status=status,
                    updated_at=now,
                    version=int(row["version"]) + 1,
                )
            )
            self._add_timeline(
                connection,
                conversation_id,
                "ops_takeover_started",
                {},
                now,
            )
        return self.get_conversation(conversation_id)

    def add_ops_message(self, conversation_id: str, text: str) -> None:
        if not text.strip():
            raise ValueError("ops message cannot be empty")
        now = _utcnow()
        with self.engine.begin() as connection:
            row = connection.execute(
                _lock_rows(
                    select(self._conversations).where(
                        self._conversations.c.id == conversation_id
                    ),
                    self._conversations,
                    self.engine.dialect.name,
                )
            ).mappings().first()
            if not row:
                raise KeyError("conversation not found")
            if row["opted_out"]:
                raise PermissionError("customer opted out")
            if not row["requires_human"]:
                raise RuntimeError("operator must take over before replying")
            connection.execute(
                insert(self._messages).values(
                    id=str(uuid.uuid4()),
                    conversation_id=conversation_id,
                    direction="ops",
                    text=text,
                    created_at=now,
                )
            )
            self._add_timeline(
                connection,
                conversation_id,
                "ops_message_sent",
                {},
                now,
            )
            connection.execute(
                update(self._conversations)
                .where(self._conversations.c.id == conversation_id)
                .values(updated_at=now, version=int(row["version"]) + 1)
            )

    def add_agent_message(self, conversation_id: str, text: str) -> None:
        if not text.strip():
            raise ValueError("agent message cannot be empty")
        now = _utcnow()
        with self.engine.begin() as connection:
            exists = connection.execute(
                select(self._conversations.c.id).where(
                    self._conversations.c.id == conversation_id
                ).limit(1)
            ).first()
            if not exists:
                raise KeyError("conversation not found")
            connection.execute(
                insert(self._messages).values(
                    id=str(uuid.uuid4()),
                    conversation_id=conversation_id,
                    direction="agent",
                    text=text,
                    created_at=now,
                )
            )

    def send_due_reminders(self, *, now: datetime | None = None, limit: int = 100) -> int:
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        current = _as_utc(now or _utcnow())
        local_now = current.astimezone(IST)
        if not 8 <= local_now.hour < 21:
            return 0
        sent = 0
        with self.engine.begin() as connection:
            candidates = connection.execute(
                _lock_rows(
                    select(self._conversations)
                    .where(
                        self._conversations.c.status == ConversationStatus.ACTIVE.value,
                        self._conversations.c.opted_out.is_(False),
                        self._conversations.c.reminder_sent_at.is_(None),
                        self._conversations.c.reminder_due_at.is_not(None),
                        self._conversations.c.reminder_due_at <= current,
                    )
                    .order_by(self._conversations.c.reminder_due_at)
                    .limit(limit),
                    self._conversations,
                    self.engine.dialect.name,
                    skip_locked=True,
                )
            ).mappings().all()
            for row in candidates:
                has_customer_reply = connection.execute(
                    select(self._messages.c.id)
                    .where(
                        self._messages.c.conversation_id == row["id"],
                        self._messages.c.direction == "customer",
                    )
                    .limit(1)
                ).first()
                if has_customer_reply:
                    continue
                claimed = connection.execute(
                    update(self._conversations)
                    .where(
                        self._conversations.c.id == row["id"],
                        self._conversations.c.reminder_sent_at.is_(None),
                        self._conversations.c.opted_out.is_(False),
                    )
                    .values(
                        reminder_sent_at=current,
                        updated_at=current,
                        version=int(row["version"]) + 1,
                    )
                )
                if claimed.rowcount != 1:
                    continue
                message = _templates(row["language"])["reminder"].format(
                    brand=row["brand"]
                )
                connection.execute(
                    insert(self._messages).values(
                        id=str(uuid.uuid4()),
                        conversation_id=row["id"],
                        direction="agent",
                        text=message,
                        created_at=current,
                    )
                )
                self._add_timeline(
                    connection,
                    row["id"],
                    "customer_reminder_sent",
                    {"business_delay_minutes": _REMINDER_DELAY_BUSINESS_MINUTES},
                    current,
                )
                sent += 1
        return sent

    def ops_metrics(self) -> Mapping[str, Any]:
        with self.engine.connect() as connection:
            conversations = connection.execute(
                select(
                    self._conversations.c.id,
                    self._conversations.c.status,
                    self._conversations.c.requires_human,
                    self._conversations.c.created_at,
                )
            ).mappings().all()
            events = connection.execute(
                select(
                    self._timeline.c.conversation_id,
                    self._timeline.c.event,
                    self._timeline.c.created_at,
                ).where(
                    self._timeline.c.event.in_(
                        (
                            "customer_chat_link_issued",
                            "tms_write_succeeded",
                        )
                    )
                )
            ).mappings().all()
            customer_replies = connection.execute(
                select(self._messages.c.conversation_id)
                .where(self._messages.c.direction == "customer")
                .distinct()
            ).scalars().all()

        link_ids = {
            row["conversation_id"]
            for row in events
            if row["event"] == "customer_chat_link_issued"
        }
        successful_writes: dict[str, datetime] = {}
        for row in events:
            if row["event"] == "tms_write_succeeded":
                created_at = _as_utc(row["created_at"])
                previous = successful_writes.get(row["conversation_id"])
                if previous is None or created_at < previous:
                    successful_writes[row["conversation_id"]] = created_at
        started = {
            row["id"]: _as_utc(row["created_at"]) for row in conversations
        }
        resolution_minutes = [
            (finished - started[conversation_id]).total_seconds() / 60
            for conversation_id, finished in successful_writes.items()
            if conversation_id in started and finished >= started[conversation_id]
        ]
        from statistics import median

        return {
            "total_conversations": len(conversations),
            "contacted": None,
            "contacted_note": "No outbound messaging provider is configured; issued chat links are not confirmed deliveries.",
            "chat_links_issued": len(link_ids),
            "customer_replied": len(set(customer_replies)),
            "resolved": sum(
                row["status"] == ConversationStatus.RESOLVED.value
                for row in conversations
            ),
            "rescued": None,
            "rescued_note": "Final delivered/RTO shipment outcomes are not yet ingested.",
            "human_takeover": sum(bool(row["requires_human"]) for row in conversations),
            "median_minutes_to_tms_write": (
                median(resolution_minutes) if resolution_minutes else None
            ),
        }

    def get_ndr_backfill_page(self) -> int:
        with self.engine.connect() as connection:
            page = connection.execute(
                select(self._integration_state.c.value).where(
                    self._integration_state.c.key == "open_ndr_backfill_page"
                )
            ).scalar_one_or_none()
        return int(page) if page else 2

    def set_ndr_backfill_page(self, page: int) -> None:
        if page < 2:
            raise ValueError("backfill page must be at least 2")
        now = _utcnow()
        with self.engine.begin() as connection:
            updated = connection.execute(
                update(self._integration_state)
                .where(self._integration_state.c.key == "open_ndr_backfill_page")
                .values(value=page, updated_at=now)
            )
            if updated.rowcount == 0:
                connection.execute(
                    insert(self._integration_state).values(
                        key="open_ndr_backfill_page",
                        value=page,
                        updated_at=now,
                    )
                )

    def pending_outbox_count(self, conversation_id: str | None = None) -> int:
        from sqlalchemy import func

        statement = select(func.count()).select_from(self._outbox).where(
            self._outbox.c.status.in_(("pending", "in_flight"))
        )
        if conversation_id is not None:
            statement = statement.where(
                self._outbox.c.conversation_id == conversation_id
            )
        with self.engine.connect() as connection:
            return int(connection.execute(statement).scalar_one())

    def pending_outbox_ids(self, limit: int = 100) -> tuple[str, ...]:
        if limit < 1:
            raise ValueError("limit must be positive")
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(self._outbox.c.id)
                .where(self._outbox.c.status == "pending")
                .order_by(self._outbox.c.created_at, self._outbox.c.id)
                .limit(limit)
            ).scalars().all()
        return tuple(rows)

    def claim_next_outbox(
        self,
        *,
        conversation_id: str | None = None,
        outbox_id: str | None = None,
        lease_seconds: int = 120,
    ) -> OutboxRecord | None:
        now = _utcnow()
        lease_until = now + timedelta(seconds=lease_seconds)
        with self.engine.begin() as connection:
            stale = connection.execute(
                select(self._outbox.c.id).where(
                    self._outbox.c.status == "in_flight",
                    self._outbox.c.lease_until <= now,
                )
            ).scalars().all()
            if stale:
                connection.execute(
                    update(self._outbox)
                    .where(self._outbox.c.id.in_(stale))
                    .values(
                        status="pending",
                        available_at=now,
                        lease_until=None,
                        updated_at=now,
                    )
                )
            while True:
                statement = (
                    select(self._outbox)
                    .where(
                        self._outbox.c.status == "pending",
                        self._outbox.c.available_at <= now,
                    )
                    .order_by(self._outbox.c.created_at, self._outbox.c.id)
                    .limit(1)
                )
                if conversation_id is not None:
                    statement = statement.where(
                        self._outbox.c.conversation_id == conversation_id
                    )
                if outbox_id is not None:
                    statement = statement.where(self._outbox.c.id == outbox_id)
                row = connection.execute(statement).mappings().first()
                if not row:
                    return None
                conversation = connection.execute(
                    _lock_rows(
                        select(self._conversations).where(
                            self._conversations.c.id == row["conversation_id"]
                        ),
                        self._conversations,
                        self.engine.dialect.name,
                    )
                ).mappings().one()
                locked_row = connection.execute(
                    _lock_rows(
                        select(self._outbox).where(
                            self._outbox.c.id == row["id"],
                            self._outbox.c.status == "pending",
                            self._outbox.c.available_at <= now,
                        ),
                        self._outbox,
                        self.engine.dialect.name,
                        skip_locked=True,
                    )
                ).mappings().first()
                if not locked_row:
                    continue
                row = locked_row
                if conversation["opted_out"] and row["action_type"] != "opt_out":
                    connection.execute(
                        update(self._outbox)
                        .where(self._outbox.c.id == row["id"])
                        .values(status="cancelled", updated_at=now)
                    )
                    self._add_timeline(
                        connection,
                        row["conversation_id"],
                        "pending_action_cancelled_for_opt_out",
                        {"action_type": row["action_type"]},
                        now,
                    )
                    continue
                connection.execute(
                    update(self._outbox)
                    .where(self._outbox.c.id == row["id"])
                    .values(
                        status="in_flight",
                        attempt_count=int(row["attempt_count"]) + 1,
                        lease_until=lease_until,
                        updated_at=now,
                    )
                )
                self._add_timeline(
                    connection,
                    row["conversation_id"],
                    "tms_write_started",
                    {
                        "action_type": row["action_type"],
                        "attempt": int(row["attempt_count"]) + 1,
                    },
                    now,
                )
                return OutboxRecord(
                    id=row["id"],
                    conversation_id=row["conversation_id"],
                    awb=row["awb"],
                    action_type=row["action_type"],
                    payload=row["payload"],
                    idempotency_key=row["idempotency_key"],
                    attempt_count=int(row["attempt_count"]) + 1,
                )

    def finish_outbox(
        self,
        record: OutboxRecord,
        *,
        succeeded: bool,
        retryable: bool = False,
        retry_delay_seconds: float = 0,
        max_attempts: int = 4,
        error_code: str | None = None,
        emit_customer_completion_message: bool = True,
    ) -> OutboxResult:
        now = _utcnow()
        with self.engine.begin() as connection:
            conversation = connection.execute(
                _lock_rows(
                    select(self._conversations).where(
                        self._conversations.c.id == record.conversation_id
                    ),
                    self._conversations,
                    self.engine.dialect.name,
                )
            ).mappings().one()
            row = connection.execute(
                _lock_rows(
                    select(self._outbox).where(self._outbox.c.id == record.id),
                    self._outbox,
                    self.engine.dialect.name,
                )
            ).mappings().first()
            if not row:
                raise KeyError("outbox action not found")
            if succeeded:
                status = "succeeded"
                event_name = "tms_write_succeeded"
            elif retryable and int(row["attempt_count"]) < max_attempts:
                status = "pending"
                event_name = "tms_write_retry_scheduled"
            else:
                status = "failed"
                event_name = "tms_write_failed"
            available_at = now + timedelta(seconds=max(0, retry_delay_seconds))
            connection.execute(
                update(self._outbox)
                .where(self._outbox.c.id == record.id)
                .values(
                    status=status,
                    available_at=available_at,
                    lease_until=None,
                    last_error_code=None if succeeded else error_code,
                    updated_at=now,
                )
            )
            self._add_timeline(
                connection,
                record.conversation_id,
                event_name,
                {
                    "action_type": record.action_type,
                    "attempt": int(row["attempt_count"]),
                    **({"error_code": error_code} if error_code else {}),
                },
                now,
            )
            if (
                succeeded
                and not conversation["opted_out"]
                and record.action_type != "opt_out"
            ):
                if emit_customer_completion_message:
                    connection.execute(
                        insert(self._messages).values(
                            id=str(uuid.uuid4()),
                            conversation_id=record.conversation_id,
                            direction="agent",
                            text=action_completion_message(conversation["language"]),
                            created_at=now,
                        )
                    )
                self._add_timeline(
                    connection,
                    record.conversation_id,
                    "customer_action_confirmed",
                    {"action_type": record.action_type},
                    now,
                )
            changes: dict[str, Any] = {
                "updated_at": now,
                "version": int(conversation["version"]) + 1,
            }
            if succeeded and not conversation["opted_out"]:
                changes["status"] = ConversationStatus.RESOLVED.value
                changes["state"] = "resolved"
            elif status == "failed":
                changes["requires_human"] = True
                changes["status"] = ConversationStatus.HUMAN_REQUIRED.value
                self._add_timeline(
                    connection,
                    record.conversation_id,
                    "ops_handoff_required",
                    {"reason": "tms_write_failed", "action_type": record.action_type},
                    now,
                )
            elif succeeded and conversation["opted_out"] and record.action_type != "opt_out":
                changes["requires_human"] = True
                self._add_timeline(
                    connection,
                    record.conversation_id,
                    "inflight_write_completed_after_opt_out",
                    {"reason": "write_completed_after_opt_out"},
                    now,
                )
            connection.execute(
                update(self._conversations)
                .where(self._conversations.c.id == record.conversation_id)
                .values(**changes)
            )
        return OutboxResult(
            id=record.id,
            action_type=record.action_type,
            status=status,
            retryable=status == "pending",
        )


class ConversationAgent:
    def __init__(
        self,
        store: WorkflowStore,
        tms_client: TmsClient,
        *,
        clock: Callable[[], datetime] | None = None,
        address_parser: AddressParser | None = None,
        llm_phraser: Any | None = None,
        require_live_llm: bool = False,
        on_llm_stream: Callable[[str, str], None] | None = None,
    ) -> None:
        self.store = store
        self.tms_client = tms_client
        self.clock = clock or (lambda: datetime.now(IST))
        self.address_parser = address_parser or AddressParser()
        self._phraser = llm_phraser  # LlmPhraser instance or None
        self._require_live_llm = require_live_llm
        self._on_llm_stream = on_llm_stream
        self._pii_masker = PiiMasker()

    # ------------------------------------------------------------------
    # Legacy calls retain deterministic fallbacks; demo calls require live replies.
    # ------------------------------------------------------------------

    def _phrase(
        self,
        reply: str,
        conversation: "ConversationRecord",
        *,
        customer_text: str | None = None,
        address_fields: "AddressFields | None" = None,
    ) -> str:
        """Return an LLM-rephrased version of *reply*, or *reply* unchanged."""
        if self._require_live_llm:
            if self._phraser is None or not self._phraser.enabled:
                raise LiveReplyUnavailable("Live AI replies are not configured.")
            address_data = conversation.state_data.get("address", {})
            address_fields = address_fields or _address_from_state(
                address_data if isinstance(address_data, Mapping) else {}
            )
            sensitive_values = address_fields.sensitive_values()
            history = []
            for message in self.store.messages(conversation.id)[-20:]:
                content = self._pii_masker.mask(
                    message["text"],
                    sensitive_values=sensitive_values,
                )
                if (
                    message["direction"] == "customer"
                    and conversation.state == "awaiting_address"
                    and not address_fields.complete
                ):
                    content = "[REDACTED_ADDRESS_MESSAGE]"
                history.append(
                    {
                        "role": (
                            "assistant"
                            if message["direction"] in {"agent", "ops"}
                            else "user"
                        ),
                        "content": content,
                    }
                )
            masked_customer_text = (
                self._pii_masker.mask_for_model(
                    customer_text,
                    address_fields=address_fields,
                    address_expected=(
                        conversation.state == "awaiting_address"
                        and not address_fields.complete
                    ),
                )
                if customer_text
                else ""
            )
            masked_reply = self._pii_masker.mask(
                reply,
                sensitive_values=sensitive_values,
            )
            stream_callback = self._on_llm_stream
            if stream_callback is not None:
                stream_callback("assistant_start", "")
            try:
                stream_arguments: dict[str, Callable[[str], None]] = {}
                if stream_callback is not None:
                    stream_arguments["on_token"] = lambda token: stream_callback(
                        "assistant_token", token
                    )
                result = self._phraser.respond_contextually(
                    masked_reply,
                    conversation.language,
                    conversation_state=conversation.state,
                    reason_code=conversation.reason_code,
                    history=history,
                    current_customer_message=masked_customer_text,
                    **stream_arguments,
                )
            except LiveReplyUnavailable:
                if stream_callback is not None:
                    stream_callback("assistant_failed", "")
                raise
            if stream_callback is not None:
                stream_callback("assistant_end", result)
            return result
        if self._phraser is None or not self._phraser.enabled:
            return reply
        masked: str | None = None
        if customer_text:
            masked = self._pii_masker.mask_for_model(
                customer_text,
                address_fields=address_fields,
                address_expected=address_fields is not None,
            )
        return self._phraser.phrase(reply, conversation.language, masked_customer_text=masked)

    def _clarify(
        self,
        customer_text: str,
        conversation: "ConversationRecord",
        fallback_reply: str,
        *,
        address_fields: "AddressFields | None" = None,
    ) -> str:
        """Return an LLM clarifying question for unmatched input, or *fallback_reply*."""
        if self._require_live_llm:
            return self._phrase(
                fallback_reply,
                conversation,
                customer_text=customer_text,
                address_fields=address_fields,
            )
        if self._phraser is None or not self._phraser.enabled:
            return fallback_reply
        masked = self._pii_masker.mask_for_model(
            customer_text,
            address_fields=address_fields,
            address_expected=False,
        )
        return self._phraser.clarify(masked, conversation.language, fallback_text=fallback_reply)

    def reply_from_policy(self, conversation_id: str, approved_reply: str) -> str:
        conversation = self.store.get_conversation(conversation_id)
        return self._phrase(approved_reply, conversation)

    def start(
        self, ndr: NdrEvent, *, tms_key_ciphertext: str | None = None
    ) -> AgentTurn:
        language = _language(ndr.customer.preferred_language)
        template = _templates(language)
        if ndr.reason_code == "ADDRESS_ISSUE":
            state = "awaiting_address"
            message = template["address"]
        elif ndr.reason_code == "COD_NOT_READY":
            state = "awaiting_prepaid"
            message = template["prepaid"]
        elif ndr.reason_code == "CUSTOMER_REFUSED":
            state = "awaiting_rto"
            message = template["refused"]
        else:
            state = "awaiting_reattempt"
            message = template["unreachable"].format(brand=ndr.brand)
        # Phrase the opening message; create a lightweight stand-in record for
        # the helper since the conversation may not exist in the DB yet.
        if self._phraser is not None and self._phraser.enabled:
            from dataclasses import replace as _dc_replace  # noqa: PLC0415
            _stub = ConversationRecord(
                id="", ndr_id="", awb=ndr.awb, brand=ndr.brand,
                reason_code=ndr.reason_code, language=language,
                city=ndr.address.city, state=state,
                status=ConversationStatus.ACTIVE, state_data={},
                opted_out=False, requires_human=False, stop_ack_sent=False,
                action_sequence=0, version=0, tms_key_ciphertext=None,
                created_at=datetime.now(UTC), reminder_due_at=None,
                reminder_sent_at=None,
            )
            message = self._phrase(message, _stub)
        record, created = self.store.create_conversation(
            ndr,
            language,
            message,
            state,
            ndr.address.city,
            tms_key_ciphertext=tms_key_ciphertext,
        )
        return AgentTurn(
            conversation_id=record.id,
            messages=(message,) if created else (),
            opted_out=record.opted_out,
            handed_off=record.requires_human,
        )

    def handle_message(self, conversation_id: str, text: str) -> AgentTurn:
        try:
            return self._handle_message(conversation_id, text)
        except ConversationOptedOut:
            return AgentTurn(
                conversation_id=conversation_id,
                messages=(),
                opted_out=True,
            )
        except ConversationTurnConflict:
            return AgentTurn(
                conversation_id=conversation_id,
                messages=(),
                retryable=True,
            )

    def _save_turn(
        self,
        conversation: ConversationRecord,
        customer_text: str,
        **transition: Any,
    ) -> bool:
        return self.store.apply_turn(
            conversation.id,
            customer_text,
            expected_version=conversation.version,
            **transition,
        )

    def _handle_message(self, conversation_id: str, text: str) -> AgentTurn:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("customer message cannot be empty")
        conversation = self.store.get_conversation(conversation_id)
        template = _templates(conversation.language)

        if _is_stop(text):
            handled, escalated, retry_pending = self.store.record_opt_out(
                conversation_id, text, template["stop"]
            )
            return AgentTurn(
                conversation_id=conversation_id,
                messages=(template["stop"],) if handled else (),
                action_queued=handled or retry_pending,
                opted_out=True,
                handed_off=escalated,
            )
        if conversation.opted_out:
            return AgentTurn(conversation_id=conversation_id, messages=(), opted_out=True)
        if conversation.status == ConversationStatus.ACTION_PENDING:
            reply = self._phrase(
                template["pending"],
                conversation,
                customer_text=text,
            )
            return AgentTurn(
                conversation_id=conversation_id,
                messages=(reply,),
                action_queued=True,
            )
        if conversation.status in {
            ConversationStatus.CLOSED,
            ConversationStatus.RESOLVED,
            ConversationStatus.HUMAN_REQUIRED,
        }:
            return AgentTurn(
                conversation_id=conversation_id,
                messages=(),
                opted_out=False,
                handed_off=conversation.requires_human,
            )

        if _ABUSE.search(text):
            reply = template["abuse"]
            self._save_turn(
                conversation,
                text,
                state="closed",
                status=ConversationStatus.CLOSED,
                state_data=conversation.state_data,
                replies=(reply,),
                events=(("abusive_customer_message", {}), ("conversation_closed", {})),
            )
            return AgentTurn(conversation_id, (reply,), handed_off=True)

        if _DISCOUNT.search(text):
            reply = self._phrase(
                template["discount"], conversation, customer_text=text
            )
            self._save_turn(
                conversation,
                text,
                state=conversation.state,
                status=ConversationStatus.ACTIVE,
                state_data=conversation.state_data,
                replies=(reply,),
                events=(("discount_or_refund_request_declined", {}),),
            )
            return AgentTurn(conversation_id, (reply,))

        if conversation.state == "awaiting_confirmation":
            return self._handle_confirmation(conversation, text, template)

        if conversation.reason_code == "ADDRESS_ISSUE" or self._looks_like_address(text):
            return self._handle_address(conversation, text, template)
        if conversation.reason_code in {
            "CUSTOMER_NOT_REACHABLE",
            "FUTURE_DELIVERY_REQUESTED",
        } or conversation.state == "awaiting_reattempt":
            return self._handle_reattempt(conversation, text, template)
        if conversation.state == "awaiting_prepaid":
            if _is_yes(text):
                return self._queue_action(
                    conversation,
                    text,
                    "prepaid",
                    {},
                    template,
                )
            if _is_no(text):
                reply = self._phrase(
                    template["redirect"], conversation, customer_text=text
                )
                self._save_turn(
                    conversation,
                    text,
                    state=conversation.state,
                    status=ConversationStatus.ACTIVE,
                    state_data=conversation.state_data,
                    replies=(reply,),
                )
                return AgentTurn(conversation_id, (reply,))
        if conversation.state == "awaiting_rto":
            if _is_yes(text):
                return self._queue_action(
                    conversation,
                    text,
                    "rto",
                    {"reason": "customer_confirmed_refusal"},
                    template,
                )
            if re.search(
                r"\b(?:don't want|do not want|cancel|return|never ordered)\b|"
                r"अब नहीं चाहिए|वापस ले जाइए|திருப்பி அனுப்ப|வேண்டாம்",
                text,
                re.IGNORECASE,
            ):
                return self._propose(
                    conversation,
                    text,
                    "rto",
                    {"reason": "customer_confirmed_refusal"},
                    "confirm_rto",
                    template,
                )
            if _is_no(text):
                return self._handle_reattempt(conversation, text, template)

        reply = self._clarify(text, conversation, template["redirect"])
        self._save_turn(
            conversation,
            text,
            state=conversation.state,
            status=ConversationStatus.ACTIVE,
            state_data=conversation.state_data,
            replies=(reply,),
            events=(("customer_message_redirected", {}),),
        )
        return AgentTurn(conversation_id, (reply,))

    @staticmethod
    def _looks_like_address(text: str) -> bool:
        return bool(
            re.search(r"\b(?:flat|house|address|landmark|pincode|pin)\b", text, re.I)
            or re.search(r"வீட்டு\s*எண்|முகவரி|அஞ்சல்\s*குறியீடு|पता|पिन", text)
            or re.search(r"(?<!\d)[1-9]\d{5}(?!\d)", text)
        )

    def _queue_action(
        self,
        conversation: ConversationRecord,
        customer_text: str,
        action_type: str,
        payload: Mapping[str, Any],
        template: Mapping[str, str],
    ) -> AgentTurn:
        pending_reply = self._phrase(
            template["pending"],
            conversation,
            customer_text=customer_text,
        )
        self._save_turn(
            conversation,
            customer_text,
            state="action_pending",
            status=ConversationStatus.ACTION_PENDING,
            state_data=conversation.state_data,
            replies=(pending_reply,),
            action=(action_type, payload),
        )
        return AgentTurn(
            conversation.id,
            (pending_reply,),
            action_queued=True,
        )

    def _handle_address(
        self,
        conversation: ConversationRecord,
        text: str,
        template: Mapping[str, str],
    ) -> AgentTurn:
        previous = _address_from_state(
            conversation.state_data.get("address", {})
        )
        parsed = self.address_parser.parse(text, fallback_city=conversation.city)
        fields = _merge_address(previous, parsed)
        state_data = dict(conversation.state_data)
        state_data["address"] = {
            "line1": fields.line1,
            "landmark": fields.landmark,
            "city": fields.city,
            "pincode": fields.pincode,
        }
        if fields.pincode:
            try:
                serviceability = self.tms_client.check_pincode(fields.pincode)
            except TmsClientError:
                reply = self._phrase(
                    template["pincode_check_failed"], conversation, customer_text=text
                )
                self._save_turn(
                    conversation,
                    text,
                    state="awaiting_address",
                    status=ConversationStatus.ACTIVE,
                    state_data=state_data,
                    replies=(reply,),
                    events=(("pincode_check_failed", {}),),
                )
                return AgentTurn(conversation.id, (reply,))
            if not serviceability.valid or not serviceability.serviceable:
                state_data["address"]["pincode"] = None
                reply = self._phrase(
                    template["pincode_bad"], conversation, customer_text=text
                )
                self._save_turn(
                    conversation,
                    text,
                    state="awaiting_address",
                    status=ConversationStatus.ACTIVE,
                    state_data=state_data,
                    replies=(reply,),
                    events=(("pincode_rejected", {}),),
                )
                return AgentTurn(conversation.id, (reply,))

        if not fields.complete:
            missing = []
            if not fields.line1:
                missing.append("house/flat and street")
            if not fields.landmark:
                missing.append("nearby landmark")
            if not fields.city:
                missing.append("city")
            if not fields.pincode:
                missing.append("6-digit pincode")
            reply = self._phrase(
                template["address_missing"].format(fields=", ".join(missing)),
                conversation,
                customer_text=text,
                address_fields=fields,
            )
            self._save_turn(
                conversation,
                text,
                state="awaiting_address",
                status=ConversationStatus.ACTIVE,
                state_data=state_data,
                replies=(reply,),
                events=(("address_details_collected", {"complete": False}),),
            )
            return AgentTurn(conversation.id, (reply,))

        payload = {
            "line1": fields.line1,
            "landmark": fields.landmark,
            "city": fields.city,
            "pincode": fields.pincode,
        }
        summary = f"{fields.line1}, {fields.landmark}, {fields.city}, {fields.pincode}"
        return self._propose(
            conversation,
            text,
            "address",
            payload,
            "confirm_address",
            template,
            format_values={"summary": summary},
            state_data=state_data,
            event=("address_validated", {"pincode_serviceable": True}),
        )

    def _handle_reattempt(
        self,
        conversation: ConversationRecord,
        text: str,
        template: Mapping[str, str],
    ) -> AgentTurn:
        current_time = self.clock()
        if current_time.tzinfo is None:
            current_time = current_time.replace(tzinfo=IST)
        today = current_time.astimezone(IST).date()
        data = dict(conversation.state_data)
        proposed_date = _parse_reattempt_date(text, today)
        slot = _parse_slot(text)
        if proposed_date is None:
            old_date = data.get("reattempt_date")
            proposed_date = date.fromisoformat(old_date) if old_date else None
        if slot is None:
            slot = data.get("reattempt_slot")
        if proposed_date is None:
            reply = self._phrase(template["need_day"], conversation, customer_text=text)
            self._save_turn(
                conversation,
                text,
                state="awaiting_reattempt",
                status=ConversationStatus.ACTIVE,
                state_data=data,
                replies=(reply,),
            )
            return AgentTurn(conversation.id, (reply,))
        if proposed_date < today or proposed_date > today + timedelta(days=3) or proposed_date.weekday() == 6:
            reply = self._phrase(template["invalid_slot"], conversation, customer_text=text)
            self._save_turn(
                conversation,
                text,
                state="awaiting_reattempt",
                status=ConversationStatus.ACTIVE,
                state_data={},
                replies=(reply,),
                events=(("reattempt_date_rejected", {}),),
            )
            return AgentTurn(conversation.id, (reply,))
        data["reattempt_date"] = proposed_date.isoformat()
        if slot not in {"morning", "afternoon", "evening"}:
            reply = self._phrase(template["need_slot"], conversation, customer_text=text)
            self._save_turn(
                conversation,
                text,
                state="awaiting_reattempt",
                status=ConversationStatus.ACTIVE,
                state_data=data,
                replies=(reply,),
            )
            return AgentTurn(conversation.id, (reply,))
        data["reattempt_slot"] = slot
        return self._propose(
            conversation,
            text,
            "reattempt",
            {"date": proposed_date.isoformat(), "slot": slot, "note": "customer-confirmed"},
            "confirm_reattempt",
            template,
            format_values={
                "date": proposed_date.strftime("%d %b %Y"),
                "slot": slot,
            },
            state_data=data,
        )

    def _propose(
        self,
        conversation: ConversationRecord,
        customer_text: str,
        action_type: str,
        payload: Mapping[str, Any],
        confirmation_key: str,
        template: Mapping[str, str],
        *,
        format_values: Mapping[str, str] | None = None,
        state_data: Mapping[str, Any] | None = None,
        event: tuple[str, Mapping[str, Any]] | None = None,
    ) -> AgentTurn:
        data = dict(state_data or conversation.state_data)
        data["pending_action"] = {
            "action_type": action_type,
            "payload": dict(payload),
        }
        reply = template[confirmation_key].format(**(format_values or {}))
        address_fields = (
            _address_from_state(payload)
            if action_type == "address"
            else None
        )
        reply = self._phrase(
            reply,
            conversation,
            customer_text=customer_text,
            address_fields=address_fields,
        )
        events = (event,) if event else ()
        self._save_turn(
            conversation,
            customer_text,
            state="awaiting_confirmation",
            status=ConversationStatus.ACTIVE,
            state_data=data,
            replies=(reply,),
            events=events,
        )
        return AgentTurn(conversation.id, (reply,))

    def _handle_confirmation(
        self,
        conversation: ConversationRecord,
        text: str,
        template: Mapping[str, str],
    ) -> AgentTurn:
        data = dict(conversation.state_data)
        pending = data.get("pending_action")
        if not isinstance(pending, Mapping):
            reply = self._phrase(template["redirect"], conversation, customer_text=text)
            self._save_turn(
                conversation,
                text,
                state="awaiting_reattempt",
                status=ConversationStatus.ACTIVE,
                state_data={},
                replies=(reply,),
            )
            return AgentTurn(conversation.id, (reply,))
        if _is_yes(text):
            action_type = pending.get("action_type")
            payload = pending.get("payload")
            if action_type not in _CONFIRMATION_ACTIONS or not isinstance(payload, Mapping):
                raise ValueError("invalid pending action state")
            data.pop("pending_action", None)
            reply = self._phrase(
                template["pending"],
                conversation,
                customer_text=text,
            )
            self._save_turn(
                conversation,
                text,
                state="action_pending",
                status=ConversationStatus.ACTION_PENDING,
                state_data=data,
                replies=(reply,),
                action=(str(action_type), payload),
            )
            return AgentTurn(
                conversation.id,
                (reply,),
                action_queued=True,
            )
        if _is_no(text):
            data.pop("pending_action", None)
            if pending.get("action_type") == "address":
                state = "awaiting_address"
            elif pending.get("action_type") == "prepaid":
                state = "awaiting_prepaid"
            elif pending.get("action_type") == "rto":
                state = "awaiting_rto"
            else:
                state = "awaiting_reattempt"
            reply = self._phrase(template["no_change"], conversation, customer_text=text)
            self._save_turn(
                conversation,
                text,
                state=state,
                status=ConversationStatus.ACTIVE,
                state_data=data,
                replies=(reply,),
                events=(("proposed_action_declined", {}),),
            )
            return AgentTurn(conversation.id, (reply,))
        reply = self._phrase(template["redirect"], conversation, customer_text=text)
        self._save_turn(
            conversation,
            text,
            state="awaiting_confirmation",
            status=ConversationStatus.ACTIVE,
            state_data=conversation.state_data,
            replies=(reply,),
        )
        return AgentTurn(conversation.id, (reply,))

    def process_next_action(
        self, conversation_id: str | None = None
    ) -> OutboxResult | None:
        from outbox import OutboxWorker

        return OutboxWorker(self.store, self.tms_client).process_next(
            conversation_id=conversation_id
        )
