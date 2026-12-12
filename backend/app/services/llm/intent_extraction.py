import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

from pydantic import ValidationError

from app.schemas.intent import (
    FieldExtractionStatus,
    TravelIntent,
    TravelIntentRequest,
    TravelIntentResponse,
)
from app.schemas.trip import CurrencyCode, TransportPreference, TravelPreference
from app.services.llm.base import (
    IntentExtractionError,
    IntentModelOutputError,
    LLMCompletionResult,
)
from app.services.llm.gateway import LLMGateway

_THINK_BLOCK_RE = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL | re.IGNORECASE)

_ALL_INTENT_FIELD_NAMES: Tuple[str, ...] = (
    "source",
    "destination",
    "departure_date",
    "return_date",
    "trip_duration_days",
    "travelers",
    "total_budget",
    "currency",
    "transport_preference",
    "include_hotel_recommendations",
    "travel_preferences",
    "interests_and_activities",
    "accommodation_preferences",
    "constraints",
)


def build_intent_extraction_messages(
    query: str,
    *,
    reference_date: Optional[date] = None,
) -> List[Dict[str, str]]:
    """Construct strict JSON extraction prompt messages for cloud LLM providers."""
    allowed_currencies = ", ".join(c.value for c in CurrencyCode)
    allowed_transports = ", ".join(t.value for t in TransportPreference)
    allowed_prefs = ", ".join(p.value for p in TravelPreference)

    ref_line = (
        f"Reference date provided by caller: {reference_date.isoformat()}. "
        "Even with a reference date, vague spans like 'next month' or 'next week' without a "
        "specific day MUST remain status='unresolved' with value=null."
        if reference_date is not None
        else "No reference date was provided. Any relative or vague date phrase MUST have "
        "status='unresolved', value=null, and raw_text preserving the phrase."
    )

    system_prompt = (
        "You are TripMate AI's strict travel intent extractor.\n"
        "Extract ONLY facts explicitly stated in the user's travel request into a single JSON object "
        "matching the TravelIntent schema below. Do NOT guess, assume, or fabricate missing details.\n\n"
        "Every top-level field MUST be an object with shape:\n"
        '{"status": "extracted|missing|unresolved|unspecified", "value": <typed or null>, '
        '"raw_text": <string or null>, "confidence": <0..1 or null>, "notes": <string or null>}\n\n'
        "Status rules:\n"
        '- "extracted": Explicitly stated and unambiguous. `value` MUST be non-null.\n'
        '- "unresolved": Mentioned vaguely or relatively (e.g., "next month", "my family", '
        '"soon"). `value` MUST be null, `raw_text` MUST capture the user phrase, and `notes` '
        "MUST briefly explain why clarification is needed.\n"
        '- "missing": Required trip field not mentioned (use for omitted source, destination, '
        "departure_date, return_date, trip_duration_days, travelers). `value` MUST be null.\n"
        '- "unspecified": Optional field or budget/preference not stated or left open (e.g. '
        "unmentioned budget, transport, hotels, activities, constraints). `value` MUST be null.\n"
        "- NEVER compute or guess `trip_duration_days` by subtracting `departure_date` from `return_date`. "
        "Only mark `trip_duration_days` as 'extracted' if the user explicitly states a day count (e.g. '5 days' or '5-day'). Otherwise set it to 'missing'.\n\n"
        "Allowed top-level keys (no extra keys):\n"
        "- source (string: origin city or airport)\n"
        "- destination (string: destination city or airport)\n"
        "- departure_date (YYYY-MM-DD date string or null)\n"
        "- return_date (YYYY-MM-DD date string or null)\n"
        "- trip_duration_days (integer >= 1 or null)\n"
        "- travelers (integer 1..20 or null)\n"
        "- total_budget (number >= 0 or null)\n"
        f"- currency (one of: {allowed_currencies}; or null)\n"
        f"- transport_preference (one of: {allowed_transports}; or null)\n"
        "- include_hotel_recommendations (boolean or null)\n"
        f"- travel_preferences (list from: {allowed_prefs}; or null)\n"
        "- interests_and_activities (list of strings or null: include any specific places, landmarks, monuments, or must-visit spots mentioned for the destination, e.g. ['Red Fort', 'India Gate'])\n"
        "- accommodation_preferences (list of strings or null)\n"
        "- constraints (list of strings or null)\n\n"
        f"{ref_line}\n"
        "Return ONLY valid JSON with no markdown prose outside the JSON object."
    )

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": query},
    ]


def _strip_json_noise(candidate: str) -> str:
    """Clean common LLM JSON formatting quirks (code fences, trailing commas, JS comments)."""
    text = candidate.strip()
    # Remove single-line // comments outside strings where safe (start-of-line comments)
    text = re.sub(r"(?m)^\s*//.*$", "", text)
    # Remove trailing commas before } or ]
    text = re.sub(r",\s*([}\]])", r"\1", text)
    return text.strip()


def parse_intent_json_output(raw_output: str) -> Dict[str, Any]:
    """Parse raw LLM text into a JSON dictionary, rejecting malformed or non-object payloads."""
    cleaned = _THINK_BLOCK_RE.sub("", raw_output.strip())
    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    if not cleaned:
        raise IntentModelOutputError(
            "LLM provider returned an empty intent payload.",
            category="invalid_json",
        )

    candidates = [cleaned, _strip_json_noise(cleaned)]
    first_brace = cleaned.find("{")
    last_brace = cleaned.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        extracted_obj = cleaned[first_brace : last_brace + 1]
        candidates.append(extracted_obj)
        candidates.append(_strip_json_noise(extracted_obj))

    parsed: Any = None
    last_exc: Optional[json.JSONDecodeError] = None
    for candidate in candidates:
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
            last_exc = None
            break
        except json.JSONDecodeError as exc:
            last_exc = exc

    if last_exc is not None:
        raise IntentModelOutputError(
            f"LLM provider returned malformed JSON output (line {last_exc.lineno}, column {last_exc.colno}).",
            category="invalid_json",
        ) from last_exc

    if not isinstance(parsed, dict):
        raise IntentModelOutputError(
            "LLM JSON output must be a top-level JSON object.",
            category="invalid_json",
        )

    return parsed


def analyze_intent_completeness(
    intent: TravelIntent,
) -> Tuple[List[str], List[str], List[str], List[str]]:
    """Deterministically compute missing, unresolved, unspecified fields and helpful warnings."""
    missing_required: List[str] = []
    unresolved_fields: List[str] = []
    unspecified_fields: List[str] = []
    warnings: List[str] = []

    for field_name in _ALL_INTENT_FIELD_NAMES:
        field_obj = getattr(intent, field_name)
        if field_obj.status == FieldExtractionStatus.UNRESOLVED:
            unresolved_fields.append(field_name)
            phrase = f" ('{field_obj.raw_text}')" if field_obj.raw_text else ""
            note = f" {field_obj.notes}" if field_obj.notes else ""
            warnings.append(
                f"Field '{field_name}'{phrase} could not be resolved to an exact value.{note}".strip()
            )
        elif field_obj.status == FieldExtractionStatus.UNSPECIFIED:
            unspecified_fields.append(field_name)

    if intent.source.status != FieldExtractionStatus.EXTRACTED:
        missing_required.append("source")
    if intent.destination.status != FieldExtractionStatus.EXTRACTED:
        missing_required.append("destination")
    if intent.departure_date.status != FieldExtractionStatus.EXTRACTED:
        missing_required.append("departure_date")
    if (
        intent.return_date.status != FieldExtractionStatus.EXTRACTED
        and intent.trip_duration_days.status != FieldExtractionStatus.EXTRACTED
    ):
        missing_required.append("return_date")
    if intent.travelers.status != FieldExtractionStatus.EXTRACTED:
        missing_required.append("travelers")
    if intent.total_budget.status != FieldExtractionStatus.EXTRACTED:
        missing_required.append("total_budget")

    if (
        intent.total_budget.status == FieldExtractionStatus.EXTRACTED
        and intent.currency.status != FieldExtractionStatus.EXTRACTED
    ):
        warnings.append(
            "Budget amount was extracted without an explicit currency; please confirm budget currency."
        )
    if (
        intent.currency.status == FieldExtractionStatus.EXTRACTED
        and intent.total_budget.status != FieldExtractionStatus.EXTRACTED
    ):
        warnings.append(
            "Currency was mentioned without an explicit total budget amount."
        )

    if (
        intent.departure_date.status == FieldExtractionStatus.EXTRACTED
        and intent.return_date.status == FieldExtractionStatus.EXTRACTED
        and intent.trip_duration_days.status == FieldExtractionStatus.EXTRACTED
        and intent.departure_date.value is not None
        and intent.return_date.value is not None
        and intent.trip_duration_days.value is not None
    ):
        expected_days = (intent.return_date.value - intent.departure_date.value).days + 1
        if expected_days != intent.trip_duration_days.value:
            warnings.append(
                f"Extracted dates span {expected_days} days, while stated trip_duration_days is "
                f"{intent.trip_duration_days.value}."
            )

    return missing_required, unresolved_fields, unspecified_fields, warnings


_MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}


def _extract_dates_deterministically(text: str, ref_date: Optional[date]) -> List[date]:
    """Extract explicit ISO or Month-Day dates from free text."""
    found: List[date] = []
    today = ref_date or date.today()

    for m in re.finditer(r"\b(20\d{2})-(\d{2})-(\d{2})\b", text):
        try:
            found.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            pass

    if len(found) < 2:
        month_pat = "|".join(_MONTH_MAP.keys())
        for m in re.finditer(
            rf"\b(?:({month_pat})\s+(\d{{1,2}})|(\d{{1,2}})\s+({month_pat}))(?:,?\s*(20\d{{2}}))?\b",
            text,
            re.IGNORECASE,
        ):
            mon_str = (m.group(1) or m.group(4)).lower()
            day_num = int(m.group(2) or m.group(3))
            year_num = int(m.group(5)) if m.group(5) else today.year
            mon_num = _MONTH_MAP.get(mon_str)
            if mon_num:
                try:
                    d = date(year_num, mon_num, day_num)
                    if not m.group(5) and d < today:
                        d = date(year_num + 1, mon_num, day_num)
                    if d not in found:
                        found.append(d)
                except ValueError:
                    pass

    if not found:
        if re.search(r"\btomorrow\b", text, re.IGNORECASE):
            found.append(today + timedelta(days=1))
        elif (in_days := re.search(r"\bin\s+(\d{1,3})\s+days?\b", text, re.IGNORECASE)):
            found.append(today + timedelta(days=int(in_days.group(1))))

    return found


def parse_intent_deterministically(
    query: str,
    reference_date: Optional[date] = None,
) -> TravelIntent:
    """Deterministic Python fallback parser when all cloud LLM providers fail."""
    text = " ".join(str(query).strip().split())
    payload: Dict[str, Any] = {}

    route_m = re.search(
        r"\bfrom\s+([A-Za-z][A-Za-z\s\(\),]{1,40}?)\s+to\s+([A-Za-z][A-Za-z\s\(\),]{1,40}?)(?=\s+(?:on|from|for|under|with|depart|return|in|\d)|\s*$|[.,;!?])",
        text,
        re.IGNORECASE,
    )
    if route_m:
        payload["source"] = {"status": "extracted", "value": route_m.group(1).strip(" ,.")}
        payload["destination"] = {"status": "extracted", "value": route_m.group(2).strip(" ,.")}
    else:
        to_m = re.search(
            r"\bto\s+([A-Za-z][A-Za-z\s\(\),]{1,40}?)(?=\s+(?:on|from|for|under|with|depart|return|in|\d)|\s*$|[.,;!?])",
            text,
            re.IGNORECASE,
        )
        if to_m:
            payload["destination"] = {"status": "extracted", "value": to_m.group(1).strip(" ,.")}

    dur_m = re.search(r"\b(\d{1,2})\s*-?\s*days?\b", text, re.IGNORECASE)
    if dur_m:
        days_val = max(1, min(60, int(dur_m.group(1))))
        payload["trip_duration_days"] = {"status": "extracted", "value": days_val}

    dates = _extract_dates_deterministically(text, reference_date)
    if len(dates) >= 1:
        payload["departure_date"] = {"status": "extracted", "value": dates[0].isoformat()}
    if len(dates) >= 2 and dates[1] >= dates[0]:
        payload["return_date"] = {"status": "extracted", "value": dates[1].isoformat()}

    trav_m = re.search(
        r"\b(\d{1,2})\s*(?:travelers?|travellers?|people|persons?|adults?|guests?|pax)\b",
        text,
        re.IGNORECASE,
    )
    if trav_m:
        payload["travelers"] = {"status": "extracted", "value": max(1, min(20, int(trav_m.group(1))))}
    elif re.search(r"\bsolo\b", text, re.IGNORECASE):
        payload["travelers"] = {"status": "extracted", "value": 1}
    elif re.search(r"\bcouple\b", text, re.IGNORECASE):
        payload["travelers"] = {"status": "extracted", "value": 2}

    bud_m = re.search(
        r"(?:₹|rs\.?|inr|usd|\$|eur|€|gbp|£|aed|budget|under)\s*(\d[\d,]*(?:\.\d+)?)\s*(k)?\b",
        text,
        re.IGNORECASE,
    )
    if bud_m:
        amt = float(bud_m.group(1).replace(",", ""))
        if bud_m.group(2):
            amt *= 1000
        payload["total_budget"] = {"status": "extracted", "value": amt}

    for cur_code, pat in [
        ("INR", r"(?:₹|\brs\.?\b|\binr\b)"),
        ("USD", r"(?:\$|\busd\b)"),
        ("EUR", r"(?:€|\beur\b)"),
        ("GBP", r"(?:£|\bgbp\b)"),
        ("AED", r"\baed\b"),
    ]:
        if re.search(pat, text, re.IGNORECASE):
            payload["currency"] = {"status": "extracted", "value": cur_code}
            break

    for mode in ("flight", "train", "bus"):
        if re.search(rf"\b{mode}s?\b", text, re.IGNORECASE):
            payload["transport_preference"] = {"status": "extracted", "value": mode}
            break

    pref_hits = [
        label
        for label, kw in [
            ("Beaches", r"\bbeach(?:es)?\b"),
            ("Adventure", r"\badventure\b"),
            ("Relaxation", r"\brelax(?:ation)?\b"),
            ("Heritage & Culture", r"\b(?:heritage|culture|history|temple|fort)\b"),
            ("Local Food", r"\b(?:food|cuisine|culinary)\b"),
            ("Nature & Wildlife", r"\b(?:nature|wildlife|mountain|hill)\b"),
            ("Nightlife", r"\bnightlife\b"),
            ("Shopping", r"\bshopping\b"),
            ("Family Friendly", r"\bfamily\b"),
        ]
        if re.search(kw, text, re.IGNORECASE)
    ]
    if pref_hits:
        payload["travel_preferences"] = {"status": "extracted", "value": pref_hits}

    return TravelIntent.model_validate(payload)


class IntentExtractionService:
    """Service orchestrating provider-agnostic intent extraction and Pydantic validation."""

    def __init__(self, gateway: Optional[LLMGateway] = None) -> None:
        self._gateway = gateway

    def _get_gateway(self) -> LLMGateway:
        return self._gateway or LLMGateway()

    @staticmethod
    def _parse_and_validate_intent(raw_content: str) -> TravelIntent:
        parsed_dict = parse_intent_json_output(raw_content)
        try:
            return TravelIntent.model_validate(parsed_dict)
        except ValidationError as exc:
            first_err = exc.errors()[0] if exc.errors() else {}
            loc = ".".join(str(part) for part in first_err.get("loc", ())) or "intent"
            msg = str(first_err.get("msg") or "Invalid extracted intent schema.")
            if msg.startswith("Value error, "):
                msg = msg[len("Value error, ") :]
            raise IntentModelOutputError(
                f"Extracted intent failed schema validation at '{loc}': {msg}",
                category="validation_error",
            ) from exc

    async def extract_intent(
        self,
        payload: TravelIntentRequest,
        *,
        allow_deterministic_fallback: bool = False,
    ) -> TravelIntentResponse:
        """Extract typed TravelIntent from free text without executing travel planning."""
        gateway = self._get_gateway()
        request_id = f"intent_{uuid4().hex[:12]}"
        created_at = datetime.now(timezone.utc)

        messages = build_intent_extraction_messages(
            payload.query,
            reference_date=payload.reference_date,
        )
        try:
            intent, completion = await gateway.complete_structured_json(
                messages,
                self._parse_and_validate_intent,
            )
        except IntentExtractionError:
            if not allow_deterministic_fallback:
                raise
            intent = parse_intent_deterministically(
                payload.query,
                reference_date=payload.reference_date,
            )
            completion = LLMCompletionResult(
                provider_id="local_parser",
                model_id="deterministic_fallback",
                content="{}",
                fallback_used=True,
                attempts=[],
            )

        # Guard against LLMs hallucinating trip_duration_days by subtracting dates (e.g. 28-23=5)
        if (
            intent.departure_date.status == FieldExtractionStatus.EXTRACTED
            and intent.return_date.status == FieldExtractionStatus.EXTRACTED
            and intent.trip_duration_days.status == FieldExtractionStatus.EXTRACTED
            and not re.search(r"\b\d{1,2}\s*-?\s*(?:days?|nights?)\b", payload.query, re.IGNORECASE)
        ):
            intent = intent.model_copy(
                update={
                    "trip_duration_days": intent.trip_duration_days.model_copy(
                        update={"status": FieldExtractionStatus.MISSING, "value": None, "raw_text": None}
                    )
                }
            )

        (
            missing_required,
            unresolved_fields,
            unspecified_fields,
            warnings,
        ) = analyze_intent_completeness(intent)

        if completion.fallback_used:
            warnings = [
                f"Primary LLM provider was unavailable; extracted via fallback provider '{completion.provider_id}'.",
                *warnings,
            ]

        status_value = "extracted" if not missing_required else "incomplete"
        return TravelIntentResponse(
            request_id=request_id,
            status=status_value,
            provider=completion.provider_id,
            model_id=completion.model_id,
            fallback_used=completion.fallback_used,
            created_at=created_at,
            extracted_intent=intent,
            missing_required_fields=missing_required,
            unresolved_fields=unresolved_fields,
            unspecified_fields=unspecified_fields,
            warnings=warnings,
            error=None,
        )

