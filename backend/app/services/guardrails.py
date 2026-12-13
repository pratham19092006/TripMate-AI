import ipaddress
import json
import math
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlparse

from pydantic import ValidationError

from app.agents.utils import sanitize_secret_message
from app.graph.state import FinalTripResponse
from app.services.providers.config import _is_valid_secret_value

MAX_PROVIDER_RECORDS_PER_LIST = 50
MAX_UNTRUSTED_TEXT_LENGTH = 1000

_EXTENDED_SECRET_RE = re.compile(
    r"(client_secret|secret|password|auth_token|api_token|apikey|api_key|access_key|token|key)"
    r"(\s*[=:]\s*)([^\s&\"',;]+)",
    re.IGNORECASE,
)
_BEARER_HEADER_RE = re.compile(r"(Bearer\s+)([A-Za-z0-9._\-+/=]+)", re.IGNORECASE)
_JSON_SECRET_RE = re.compile(
    r'("(?:api_key|apiKey|access_key|token|client_secret|secret|password)"\s*:\s*")([^"]+)(")',
    re.IGNORECASE,
)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PROMPT_MARKER_RE = re.compile(
    r"(<\|im_start\|>|<\|im_end\|>|<\s*/?\s*system\s*>)",
    re.IGNORECASE,
)
_TRACEBACK_RE = re.compile(r"Traceback \(most recent call last\):", re.IGNORECASE)
_IATA_RE = re.compile(r"^[A-Z]{3}$")
_STATION_RE = re.compile(r"^[A-Z0-9]{2,10}$")


@dataclass
class GuardrailOutcome:
    """Result returned by domain guardrail sanitization."""

    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    rejected_count: int = 0


def _active_env_secrets() -> List[str]:
    secrets: List[str] = []
    for key, raw in os.environ.items():
        upper = key.upper()
        if not any(marker in upper for marker in ("API_KEY", "TOKEN", "SECRET", "PASSWORD")):
            continue
        if raw and _is_valid_secret_value(raw) and len(raw.strip()) >= 6:
            secrets.append(raw.strip())
    return sorted(set(secrets), key=len, reverse=True)


def sanitize_guardrail_text(message: Optional[str]) -> Optional[str]:
    """Redact credentials, bearer tokens, JSON secrets, and active env secrets."""
    if message is None:
        return None
    cleaned = sanitize_secret_message(str(message))
    cleaned = _EXTENDED_SECRET_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = _BEARER_HEADER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _JSON_SECRET_RE.sub(r"\1[REDACTED]\3", cleaned)
    for secret_val in _active_env_secrets():
        if secret_val in cleaned:
            cleaned = cleaned.replace(secret_val, "[REDACTED]")
    return cleaned


def sanitize_untrusted_text(
    value: Any,
    *,
    max_length: int = MAX_UNTRUSTED_TEXT_LENGTH,
) -> Optional[str]:
    """Strip control characters, prompt-injection markers, and secrets from text."""
    if not isinstance(value, str):
        return None
    cleaned = _CONTROL_CHARS_RE.sub("", value)
    cleaned = _PROMPT_MARKER_RE.sub("", cleaned)
    cleaned = sanitize_guardrail_text(cleaned) or ""
    cleaned = " ".join(cleaned.strip().split())
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        cleaned = cleaned[: max_length - 3].rstrip() + "..."
    return cleaned


def contains_sensitive_or_trace_leak(payload: Any) -> bool:
    """Detect raw env secrets, stack traces, or unredacted credential markers."""
    serialized = payload if isinstance(payload, str) else json.dumps(payload, default=str)
    if _TRACEBACK_RE.search(serialized):
        return True
    for secret_val in _active_env_secrets():
        if secret_val in serialized:
            return True
    return False


def validate_safe_external_url(raw_url: Any) -> Optional[str]:
    """Accept only public http/https external URLs without credentials or local/private hosts."""
    if not isinstance(raw_url, str):
        return None
    candidate = raw_url.strip()
    if not candidate or len(candidate) > 2048:
        return None
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    if not parsed.netloc or parsed.username is not None or parsed.password is not None:
        return None

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname or hostname in ("localhost", "localhost.localdomain") or hostname.endswith(".local"):
        return None
    try:
        ip_obj = ipaddress.ip_address(hostname)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_reserved
            or ip_obj.is_multicast
            or ip_obj.is_unspecified
        ):
            return None
    except ValueError:
        # Domain name rather than IP literal
        pass

    return sanitize_guardrail_text(candidate)


def is_valid_non_negative_number(value: Any) -> bool:
    """Return True if value is a finite non-negative int/float (excluding bool)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    num = float(value)
    return math.isfinite(num) and num >= 0.0


def is_valid_currency_code(code: Any) -> Optional[str]:
    """Validate and normalize a 3-letter alphabetic ISO currency code."""
    if not isinstance(code, str):
        return None
    cleaned = code.strip().upper()
    if len(cleaned) == 3 and cleaned.isalpha():
        return cleaned
    return None


def is_valid_iso_timestamp(raw: Any) -> bool:
    """Verify ISO-8601 date or datetime string parseability."""
    if isinstance(raw, datetime):
        return True
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def is_valid_coordinates(coords: Any) -> bool:
    """Verify WGS-84 latitude [-90, 90] and longitude [-180, 180]."""
    if not isinstance(coords, Mapping):
        return False
    lat = coords.get("latitude")
    lon = coords.get("longitude")
    if isinstance(lat, bool) or isinstance(lon, bool):
        return False
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return False
    return (
        math.isfinite(float(lat))
        and math.isfinite(float(lon))
        and -90.0 <= float(lat) <= 90.0
        and -180.0 <= float(lon) <= 180.0
    )


def _cap_list(
    items: List[Any],
    label: str,
    outcome: GuardrailOutcome,
    limit: int = MAX_PROVIDER_RECORDS_PER_LIST,
) -> List[Any]:
    if len(items) > limit:
        outcome.warnings.append(
            f"Guardrail truncated {label} from {len(items)} to {limit} records."
        )
        return items[:limit]
    return items


def _append_warnings(domain_dict: Dict[str, Any], warnings: List[str]) -> None:
    if not warnings:
        return
    existing = list(domain_dict.get("warnings") or [])
    for warn in warnings:
        if warn not in existing:
            existing.append(warn)
    domain_dict["warnings"] = existing


def guard_flight_research(raw: Mapping[str, Any]) -> Tuple[Dict[str, Any], GuardrailOutcome]:
    """Validate and quarantine malformed flight provider offers and schedules."""
    cleaned = dict(raw)
    outcome = GuardrailOutcome()

    if cleaned.get("searched_at") is not None and not is_valid_iso_timestamp(cleaned["searched_at"]):
        cleaned["searched_at"] = None
        outcome.warnings.append("Flight research searched_at timestamp was malformed and cleared.")

    for code_key in ("origin_iata", "destination_iata"):
        val = cleaned.get(code_key)
        if val is not None:
            norm = str(val).strip().upper()
            if not _IATA_RE.match(norm):
                outcome.warnings.append(f"Invalid flight {code_key} '{val}' detected.")
            else:
                cleaned[code_key] = norm

    for offers_key in ("offers", "return_offers"):
        raw_offers = cleaned.get(offers_key)
        if not isinstance(raw_offers, list):
            continue
        valid_offers: List[Dict[str, Any]] = []
        seen_offer_keys: set[Tuple[Any, ...]] = set()
        for item in raw_offers:
            if not isinstance(item, Mapping):
                outcome.rejected_count += 1
                continue
            price = item.get("total_price")
            curr = is_valid_currency_code(item.get("currency"))
            if not is_valid_non_negative_number(price) or curr is None:
                outcome.rejected_count += 1
                continue
            stops = item.get("stops", 0)
            if stops is not None and (isinstance(stops, bool) or not isinstance(stops, int) or stops < 0):
                outcome.rejected_count += 1
                continue
            dur = item.get("total_duration_minutes")
            if dur is not None and (isinstance(dur, bool) or not isinstance(dur, (int, float)) or dur < 0):
                outcome.rejected_count += 1
                continue

            offer_copy = dict(item)
            offer_copy["total_price"] = round(float(price), 2)
            offer_copy["currency"] = curr

            # Validate optional external booking URLs
            for url_key in ("booking_url", "deep_link"):
                if url_key in offer_copy and offer_copy[url_key] is not None:
                    safe_url = validate_safe_external_url(offer_copy[url_key])
                    if safe_url is None:
                        outcome.warnings.append(
                            f"Removed unsafe flight external URL on offer from '{offer_copy.get('provider_id')}'."
                        )
                    offer_copy[url_key] = safe_url

            for tkey in ("expires_at", "retrieved_at", "availability_checked_at"):
                if offer_copy.get(tkey) is not None and not is_valid_iso_timestamp(offer_copy[tkey]):
                    offer_copy[tkey] = None
                    outcome.warnings.append(
                        f"Cleared malformed flight offer {tkey} timestamp."
                    )
            if offer_copy.get("available_seats") is not None and (
                isinstance(offer_copy["available_seats"], bool)
                or not isinstance(offer_copy["available_seats"], int)
                or offer_copy["available_seats"] < 0
            ):
                offer_copy["available_seats"] = None
            raw_av = str(offer_copy.get("availability_status") or "").strip().upper()
            if raw_av in ("AVAILABLE", "UNAVAILABLE", "UNKNOWN"):
                offer_copy["availability_status"] = raw_av
            elif raw_av:
                offer_copy["availability_status"] = "UNKNOWN"
            segs = offer_copy.get("segments")
            if isinstance(segs, list):
                valid_segs: List[Dict[str, Any]] = []
                seg_invalid = False
                for seg in segs:
                    if not isinstance(seg, Mapping):
                        seg_invalid = True
                        break
                    seg_copy = dict(seg)
                    for scode in ("origin_iata", "destination_iata"):
                        sval = seg_copy.get(scode)
                        if sval is not None:
                            snorm = str(sval).strip().upper()
                            if not _IATA_RE.match(snorm):
                                seg_invalid = True
                                break
                            seg_copy[scode] = snorm
                    if seg_invalid:
                        break
                    for tkey in ("departure_time", "arrival_time"):
                        if seg_copy.get(tkey) is not None and not is_valid_iso_timestamp(seg_copy[tkey]):
                            seg_copy[tkey] = None
                            outcome.warnings.append(
                                f"Cleared malformed flight segment {tkey} timestamp."
                            )
                    if seg_copy.get("duration_minutes") is not None and not is_valid_non_negative_number(
                        seg_copy["duration_minutes"]
                    ):
                        seg_invalid = True
                        break
                    valid_segs.append(seg_copy)
                if seg_invalid:
                    outcome.rejected_count += 1
                    continue
                offer_copy["segments"] = valid_segs

            dedup_key = (
                offer_copy.get("provider_id"),
                offer_copy.get("offer_id"),
                offer_copy["total_price"],
                curr,
                tuple(
                    (s.get("flight_number"), s.get("departure_time"))
                    for s in (offer_copy.get("segments") or [])
                ),
            )
            if dedup_key in seen_offer_keys:
                continue
            seen_offer_keys.add(dedup_key)
            valid_offers.append(offer_copy)

        cleaned[offers_key] = _cap_list(valid_offers, f"flight {offers_key}", outcome)

    for scheds_key in ("schedules", "return_schedules"):
        raw_schedules = cleaned.get(scheds_key)
        if not isinstance(raw_schedules, list):
            continue
        valid_scheds: List[Dict[str, Any]] = []
        seen_sched_keys: set[Tuple[Any, ...]] = set()
        for item in raw_schedules:
            if not isinstance(item, Mapping):
                outcome.rejected_count += 1
                continue
            sched_copy = dict(item)
            for name_key in ("airline_name", "carrier_name"):
                if sched_copy.get(name_key) is not None:
                    sched_copy[name_key] = sanitize_untrusted_text(sched_copy[name_key])
            for tkey in (
                "departure_time",
                "arrival_time",
                "scheduled_departure",
                "scheduled_arrival",
                "estimated_departure",
                "estimated_arrival",
            ):
                if sched_copy.get(tkey) is not None and not is_valid_iso_timestamp(sched_copy[tkey]):
                    sched_copy[tkey] = None
            dedup_key = (
                sched_copy.get("provider_id"),
                sched_copy.get("flight_number"),
                sched_copy.get("origin_iata"),
                sched_copy.get("destination_iata"),
                sched_copy.get("scheduled_departure") or sched_copy.get("departure_time"),
            )
            if dedup_key in seen_sched_keys:
                continue
            seen_sched_keys.add(dedup_key)
            valid_scheds.append(sched_copy)
        cleaned[scheds_key] = _cap_list(valid_scheds, f"flight {scheds_key}", outcome)

    if outcome.rejected_count > 0:
        outcome.warnings.append(
            f"Quarantined {outcome.rejected_count} malformed flight record(s) at guardrail boundary."
        )
    _append_warnings(cleaned, outcome.warnings)
    return cleaned, outcome


def guard_train_research(raw: Mapping[str, Any]) -> Tuple[Dict[str, Any], GuardrailOutcome]:
    """Validate and quarantine malformed train schedules, availability, and fares."""
    cleaned = dict(raw)
    outcome = GuardrailOutcome()

    if cleaned.get("searched_at") is not None and not is_valid_iso_timestamp(cleaned["searched_at"]):
        cleaned["searched_at"] = None
        outcome.warnings.append("Train research searched_at timestamp was malformed and cleared.")

    for skey in ("origin_station", "destination_station"):
        sval = cleaned.get(skey)
        if sval is not None:
            snorm = str(sval).strip().upper()
            if not _STATION_RE.match(snorm):
                outcome.warnings.append(f"Invalid rail station code '{sval}' on {skey}.")
            else:
                cleaned[skey] = snorm

    for fares_key in ("fares", "return_fares"):
        if not isinstance(cleaned.get(fares_key), list):
            continue
        valid_fares: List[Dict[str, Any]] = []
        seen_fares: set[Tuple[Any, ...]] = set()
        for fare in cleaned[fares_key]:
            if not isinstance(fare, Mapping):
                outcome.rejected_count += 1
                continue
            amount = fare.get("total_fare")
            curr = is_valid_currency_code(fare.get("currency") or "INR")
            if not is_valid_non_negative_number(amount) or curr is None:
                outcome.rejected_count += 1
                continue
            f_copy = dict(fare)
            f_copy["total_fare"] = round(float(amount), 2)
            f_copy["currency"] = curr
            dedup_key = (
                f_copy.get("provider_id"),
                f_copy.get("train_number"),
                f_copy.get("travel_class"),
                f_copy["total_fare"],
                curr,
            )
            if dedup_key in seen_fares:
                continue
            seen_fares.add(dedup_key)
            valid_fares.append(f_copy)
        cleaned[fares_key] = _cap_list(valid_fares, f"train {fares_key}", outcome)

    for avail_key in ("availability", "return_availability"):
        if not isinstance(cleaned.get(avail_key), list):
            continue
        valid_avail: List[Dict[str, Any]] = []
        for av in cleaned[avail_key]:
            if not isinstance(av, Mapping):
                outcome.rejected_count += 1
                continue
            invalid_count = False
            for count_key in ("available_seats", "available_count", "waitlist_count", "rac_count"):
                cval = av.get(count_key)
                if cval is not None and (isinstance(cval, bool) or not isinstance(cval, int) or cval < 0):
                    invalid_count = True
                    break
            if invalid_count:
                outcome.rejected_count += 1
                continue
            valid_avail.append(dict(av))
        cleaned[avail_key] = _cap_list(valid_avail, f"train {avail_key}", outcome)

    for scheds_key in ("schedules", "return_schedules"):
        if not isinstance(cleaned.get(scheds_key), list):
            continue
        valid_scheds: List[Dict[str, Any]] = []
        seen_scheds: set[Tuple[Any, ...]] = set()
        for sched in cleaned[scheds_key]:
            if not isinstance(sched, Mapping):
                outcome.rejected_count += 1
                continue
            s_copy = dict(sched)
            if s_copy.get("train_name") is not None:
                s_copy["train_name"] = sanitize_untrusted_text(s_copy["train_name"])
            dedup_key = (s_copy.get("provider_id"), s_copy.get("train_number"))
            if dedup_key in seen_scheds and s_copy.get("train_number"):
                continue
            seen_scheds.add(dedup_key)
            valid_scheds.append(s_copy)
        cleaned[scheds_key] = _cap_list(valid_scheds, f"train {scheds_key}", outcome)

    if outcome.rejected_count > 0:
        outcome.warnings.append(
            f"Quarantined {outcome.rejected_count} malformed train record(s) at guardrail boundary."
        )
    _append_warnings(cleaned, outcome.warnings)
    return cleaned, outcome


def guard_bus_research(raw: Mapping[str, Any]) -> Tuple[Dict[str, Any], GuardrailOutcome]:
    """Validate commercial intercity bus trips separately from Transitland GTFS routes."""
    cleaned = dict(raw)
    outcome = GuardrailOutcome()

    if cleaned.get("searched_at") is not None and not is_valid_iso_timestamp(cleaned["searched_at"]):
        cleaned["searched_at"] = None
        outcome.warnings.append("Bus research searched_at timestamp was malformed and cleared.")

    for trips_key in ("intercity_trips", "return_intercity_trips"):
        if not isinstance(cleaned.get(trips_key), list):
            continue
        valid_trips: List[Dict[str, Any]] = []
        seen_trips: set[Tuple[Any, ...]] = set()
        for trip in cleaned[trips_key]:
            if not isinstance(trip, Mapping):
                outcome.rejected_count += 1
                continue
            if trip.get("provider_id") == "transitland":
                outcome.rejected_count += 1
                outcome.warnings.append(
                    f"Quarantined misclassified Transitland GTFS record from {trips_key}."
                )
                continue
            t_copy = dict(trip)
            fare = t_copy.get("fare")
            if isinstance(fare, Mapping):
                f_amt = fare.get("fare_amount")
                f_curr = is_valid_currency_code(fare.get("currency") or "INR")
                if not is_valid_non_negative_number(f_amt) or f_curr is None:
                    outcome.rejected_count += 1
                    continue
                fare_copy = dict(fare)
                fare_copy["fare_amount"] = round(float(f_amt), 2)
                fare_copy["currency"] = f_curr
                t_copy["fare"] = fare_copy

            avail = t_copy.get("availability")
            if isinstance(avail, Mapping):
                seats = avail.get("seats_available")
                if seats is not None and (
                    isinstance(seats, bool) or not isinstance(seats, int) or seats < 0
                ):
                    outcome.rejected_count += 1
                    continue
                avail_copy = dict(avail)
                if avail_copy.get("checked_at") is not None and not is_valid_iso_timestamp(
                    avail_copy["checked_at"]
                ):
                    avail_copy["checked_at"] = None
                if not avail_copy.get("is_live_confirmed"):
                    avail_copy["availability_status"] = "UNKNOWN"
                t_copy["availability"] = avail_copy

            if t_copy.get("booking_url") is not None:
                safe_url = validate_safe_external_url(t_copy["booking_url"])
                if safe_url is None:
                    outcome.warnings.append("Removed unsafe bus external booking_url.")
                t_copy["booking_url"] = safe_url

            sched = t_copy.get("schedule") if isinstance(t_copy.get("schedule"), Mapping) else {}
            op = t_copy.get("operator") if isinstance(t_copy.get("operator"), Mapping) else {}
            dedup_key = (
                t_copy.get("provider_id"),
                op.get("operator_name"),
                sched.get("origin"),
                sched.get("destination"),
                sched.get("departure_time"),
            )
            if dedup_key in seen_trips:
                continue
            seen_trips.add(dedup_key)
            valid_trips.append(t_copy)
        cleaned[trips_key] = _cap_list(valid_trips, f"intercity bus {trips_key}", outcome)

    if isinstance(cleaned.get("transit_routes"), list):
        valid_routes: List[Dict[str, Any]] = []
        seen_routes: set[Tuple[Any, ...]] = set()
        for route in cleaned["transit_routes"]:
            if not isinstance(route, Mapping):
                outcome.rejected_count += 1
                continue
            onestop = str(route.get("onestop_id") or "").strip()
            if not onestop:
                outcome.rejected_count += 1
                continue
            dedup_key = (route.get("provider_id"), onestop)
            if dedup_key in seen_routes:
                continue
            seen_routes.add(dedup_key)
            valid_routes.append(dict(route))
        cleaned["transit_routes"] = _cap_list(valid_routes, "public transit routes", outcome)

    if outcome.rejected_count > 0:
        outcome.warnings.append(
            f"Quarantined {outcome.rejected_count} malformed bus/transit record(s) at guardrail boundary."
        )
    _append_warnings(cleaned, outcome.warnings)
    return cleaned, outcome


def guard_hotel_research(raw: Mapping[str, Any]) -> Tuple[Dict[str, Any], GuardrailOutcome]:
    """Validate Geoapify/places hotel discovery and block unsupported booking claims."""
    cleaned = dict(raw)
    outcome = GuardrailOutcome()

    if cleaned.get("searched_at") is not None and not is_valid_iso_timestamp(cleaned["searched_at"]):
        cleaned["searched_at"] = None
        outcome.warnings.append("Hotel research searched_at timestamp was malformed and cleared.")

    if cleaned.get("primary_provider") == "geoapify":
        if cleaned.get("supports_live_pricing") is True or cleaned.get("supports_live_availability") is True:
            outcome.warnings.append(
                "Quarantined unsupported Geoapify live_pricing/live_availability claim to False."
            )
        cleaned["supports_live_pricing"] = False
        cleaned["supports_live_availability"] = False

    if isinstance(cleaned.get("accommodations"), list):
        valid_accoms: List[Dict[str, Any]] = []
        seen_keys: set[str] = set()
        for acc in cleaned["accommodations"]:
            if not isinstance(acc, Mapping):
                outcome.rejected_count += 1
                continue
            acc_copy = dict(acc)
            if acc_copy.get("coordinates") is not None and not is_valid_coordinates(acc_copy["coordinates"]):
                outcome.rejected_count += 1
                continue
            name = sanitize_untrusted_text(acc_copy.get("name")) if acc_copy.get("name") else None
            pid = str(acc_copy.get("place_id") or "").strip()
            if not pid and not name:
                outcome.rejected_count += 1
                continue
            if name:
                acc_copy["name"] = name

            if acc_copy.get("website") is not None:
                safe_site = validate_safe_external_url(acc_copy["website"])
                if safe_site is None:
                    outcome.warnings.append(
                        f"Removed unsafe hotel website URL on '{name or pid}'."
                    )
                acc_copy["website"] = safe_site

            if isinstance(acc_copy.get("contact"), Mapping) and acc_copy["contact"].get("website") is not None:
                contact_copy = dict(acc_copy["contact"])
                safe_contact_site = validate_safe_external_url(contact_copy["website"])
                if safe_contact_site is None:
                    outcome.warnings.append(
                        f"Removed unsafe hotel contact website URL on '{name or pid}'."
                    )
                contact_copy["website"] = safe_contact_site
                acc_copy["contact"] = contact_copy

            if acc_copy.get("provider_id") == "geoapify":
                if (
                    acc_copy.get("supports_live_pricing") is True
                    or acc_copy.get("supports_live_availability") is True
                    or acc_copy.get("is_bookable") is True
                ):
                    outcome.warnings.append(
                        f"Cleared unsupported live booking/pricing claim on Geoapify property '{name or pid}'."
                    )
                acc_copy["supports_live_pricing"] = False
                acc_copy["supports_live_availability"] = False
                acc_copy["is_bookable"] = False

            dedup_key = pid or f"{(name or '').lower()}:{acc_copy.get('coordinates')}"
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            valid_accoms.append(acc_copy)
        cleaned["accommodations"] = _cap_list(valid_accoms, "accommodations", outcome)

    if outcome.rejected_count > 0:
        outcome.warnings.append(
            f"Quarantined {outcome.rejected_count} malformed accommodation record(s) at guardrail boundary."
        )
    _append_warnings(cleaned, outcome.warnings)
    return cleaned, outcome


def guard_destination_research(raw: Mapping[str, Any]) -> Tuple[Dict[str, Any], GuardrailOutcome]:
    """Validate destination attraction records, coordinates, URLs, and deduplicate."""
    cleaned = dict(raw)
    outcome = GuardrailOutcome()

    if cleaned.get("searched_at") is not None and not is_valid_iso_timestamp(cleaned["searched_at"]):
        cleaned["searched_at"] = None
        outcome.warnings.append(
            "Destination research searched_at timestamp was malformed and cleared."
        )

    if isinstance(cleaned.get("attractions"), list):
        valid_attrs: List[Dict[str, Any]] = []
        seen_keys: set[str] = set()
        for attr in cleaned["attractions"]:
            if not isinstance(attr, Mapping):
                outcome.rejected_count += 1
                continue
            attr_copy = dict(attr)
            if attr_copy.get("coordinates") is not None and not is_valid_coordinates(attr_copy["coordinates"]):
                outcome.rejected_count += 1
                continue
            name = sanitize_untrusted_text(attr_copy.get("name")) if attr_copy.get("name") else None
            pid = str(attr_copy.get("place_id") or "").strip()
            if not pid and not name:
                outcome.rejected_count += 1
                continue
            if name:
                attr_copy["name"] = name

            if attr_copy.get("website") is not None:
                safe_site = validate_safe_external_url(attr_copy["website"])
                if safe_site is None:
                    outcome.warnings.append(
                        f"Removed unsafe attraction website URL on '{name or pid}'."
                    )
                attr_copy["website"] = safe_site

            if isinstance(attr_copy.get("contact"), Mapping) and attr_copy["contact"].get("website") is not None:
                contact_copy = dict(attr_copy["contact"])
                safe_contact_site = validate_safe_external_url(contact_copy["website"])
                if safe_contact_site is None:
                    outcome.warnings.append(
                        f"Removed unsafe attraction contact website URL on '{name or pid}'."
                    )
                contact_copy["website"] = safe_contact_site
                attr_copy["contact"] = contact_copy

            dedup_key = pid or f"{(name or '').lower()}:{attr_copy.get('coordinates')}"
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            valid_attrs.append(attr_copy)
        cleaned["attractions"] = _cap_list(valid_attrs, "destination attractions", outcome)

    if outcome.rejected_count > 0:
        outcome.warnings.append(
            f"Quarantined {outcome.rejected_count} malformed attraction record(s) at guardrail boundary."
        )
    _append_warnings(cleaned, outcome.warnings)
    return cleaned, outcome


_DOMAIN_GUARDRAILS = {
    "flight_research": guard_flight_research,
    "train_research": guard_train_research,
    "bus_research": guard_bus_research,
    "hotel_research": guard_hotel_research,
    "destination_research": guard_destination_research,
}


def apply_domain_input_guardrails(
    state_updates: Mapping[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """Run centralized provider-input guardrails over domain sections entering TripState."""
    guarded_updates: Dict[str, Any] = dict(state_updates)
    warnings: List[str] = []

    for state_key, guard_fn in _DOMAIN_GUARDRAILS.items():
        val = guarded_updates.get(state_key)
        if isinstance(val, Mapping):
            cleaned_section, outcome = guard_fn(val)
            guarded_updates[state_key] = cleaned_section
            warnings.extend(outcome.warnings)

    return guarded_updates, warnings


def guard_final_trip_response(
    raw_response: Mapping[str, Any],
    state: Mapping[str, Any],
) -> Tuple[FinalTripResponse, List[str], List[str]]:
    """Validate and enforce final-output schema, link, pricing, and security invariants."""
    guardrail_warnings: List[str] = []
    guardrail_errors: List[str] = []
    working: Dict[str, Any] = dict(raw_response)

    # 1. Enforce booking boundary unconditionally
    if working.get("booking_completed") is True:
        guardrail_warnings.append("Final response attempted booking_completed=True; reset to False.")
        working["booking_completed"] = False

    # 2. Enforce workflow status consistency with finalized TripState
    expected_status = str(state.get("status") or "").strip().lower()
    if expected_status in ("completed", "completed_with_warnings", "failed"):
        if working.get("workflow_status") != expected_status:
            guardrail_warnings.append(
                f"Adjusted final_response workflow_status to match TripState '{expected_status}'."
            )
            working["workflow_status"] = expected_status

    # 3. Validate and sanitize external links
    safe_links: List[Dict[str, Any]] = []
    for lnk in working.get("external_links") or []:
        if not isinstance(lnk, Mapping):
            continue
        safe_url = validate_safe_external_url(lnk.get("url"))
        if safe_url is None:
            guardrail_warnings.append(
                f"Blocked unsafe external URL for '{lnk.get('label') or 'link'}'."
            )
            continue
        safe_links.append(
            {
                **lnk,
                "label": sanitize_untrusted_text(lnk.get("label")) or "Provider link",
                "url": safe_url,
                "is_booking_completed": False,
            }
        )
    working["external_links"] = safe_links[:MAX_PROVIDER_RECORDS_PER_LIST]

    # 4. Verify displayed transport prices/currencies exist in upstream research (outbound & return independently)
    fr = state.get("flight_research") if isinstance(state.get("flight_research"), Mapping) else {}
    tr = state.get("train_research") if isinstance(state.get("train_research"), Mapping) else {}
    br = state.get("bus_research") if isinstance(state.get("bus_research"), Mapping) else {}

    known_outbound_flight_prices = {
        round(float(o["total_price"]), 2)
        for o in (fr.get("offers") or [])
        if isinstance(o, Mapping) and is_valid_non_negative_number(o.get("total_price"))
    }
    known_return_flight_prices = {
        round(float(o["total_price"]), 2)
        for o in (fr.get("return_offers") or [])
        if isinstance(o, Mapping) and is_valid_non_negative_number(o.get("total_price"))
    }
    known_flight_prices = known_outbound_flight_prices | known_return_flight_prices

    known_outbound_train_prices = {
        round(float(f["total_fare"]), 2)
        for f in (tr.get("fares") or [])
        if isinstance(f, Mapping) and is_valid_non_negative_number(f.get("total_fare"))
    }
    known_return_train_prices = {
        round(float(f["total_fare"]), 2)
        for f in (tr.get("return_fares") or [])
        if isinstance(f, Mapping) and is_valid_non_negative_number(f.get("total_fare"))
    }
    known_train_prices = known_outbound_train_prices | known_return_train_prices

    known_outbound_bus_prices = {
        round(float(t["fare"]["fare_amount"]), 2)
        for t in (br.get("intercity_trips") or [])
        if isinstance(t, Mapping)
        and isinstance(t.get("fare"), Mapping)
        and is_valid_non_negative_number(t["fare"].get("fare_amount"))
    }
    known_return_bus_prices = {
        round(float(t["fare"]["fare_amount"]), 2)
        for t in (br.get("return_intercity_trips") or [])
        if isinstance(t, Mapping)
        and isinstance(t.get("fare"), Mapping)
        and is_valid_non_negative_number(t["fare"].get("fare_amount"))
    }
    known_bus_prices = known_outbound_bus_prices | known_return_bus_prices

    transport = working.get("transport")
    if isinstance(transport, Mapping) and isinstance(transport.get("options"), list):
        checked_opts: List[Dict[str, Any]] = []
        for opt in transport["options"]:
            if not isinstance(opt, Mapping):
                continue
            opt_copy = dict(opt)
            if opt_copy.get("external_url") is not None:
                opt_copy["external_url"] = validate_safe_external_url(opt_copy["external_url"])
            price_val = opt_copy.get("price")
            if price_val is not None:
                mode = opt_copy.get("mode")
                direction = str(opt_copy.get("direction") or "").strip().lower()
                rounded = round(float(price_val), 2) if is_valid_non_negative_number(price_val) else -1.0
                if mode == "public_transit":
                    opt_copy["price"] = None
                    opt_copy["currency"] = None
                    guardrail_warnings.append(
                        "Removed unsupported price from public_transit reference option."
                    )
                else:
                    flight_pool = (
                        known_return_flight_prices
                        if direction == "return"
                        else (known_outbound_flight_prices if direction == "outbound" else known_flight_prices)
                    )
                    train_pool = (
                        known_return_train_prices
                        if direction == "return"
                        else (known_outbound_train_prices if direction == "outbound" else known_train_prices)
                    )
                    bus_pool = (
                        known_return_bus_prices
                        if direction == "return"
                        else (known_outbound_bus_prices if direction == "outbound" else known_bus_prices)
                    )
                    if (
                        (mode == "flight" and rounded not in flight_pool)
                        or (mode == "train" and rounded not in train_pool)
                        or (mode == "bus" and rounded not in bus_pool)
                    ):
                        opt_copy["price"] = None
                        opt_copy["currency"] = None
                        guardrail_errors.append(
                            f"Cleared unsupported {mode} price not verified in upstream research."
                        )
            checked_opts.append(opt_copy)
        working["transport"] = {**transport, "options": checked_opts}

    # 5. Enforce Geoapify hotel discovery boundary
    hotels = working.get("hotels")
    if isinstance(hotels, Mapping):
        h_copy = dict(hotels)
        cleaned_accoms = []
        for acc in h_copy.get("accommodations") or []:
            if not isinstance(acc, Mapping):
                continue
            acc_copy = dict(acc)
            if acc_copy.get("website") is not None:
                acc_copy["website"] = validate_safe_external_url(acc_copy["website"])
            if acc_copy.get("image_url") is not None:
                acc_copy["image_url"] = validate_safe_external_url(acc_copy["image_url"])
            if acc_copy.get("provider_id") == "geoapify":
                if acc_copy.get("is_bookable") is True or acc_copy.get("price_available") is True:
                    guardrail_errors.append(
                        "Quarantined unsupported booking/pricing claim on Geoapify accommodation."
                    )
                acc_copy["is_bookable"] = False
                acc_copy["price_available"] = False
            cleaned_accoms.append(acc_copy)
        h_copy["accommodations"] = cleaned_accoms
        working["hotels"] = h_copy

    # 6. Sanitize warnings and summary text against leaks or injection markers
    working["summary_text"] = (
        sanitize_untrusted_text(working.get("summary_text"), max_length=2000)
        or "Trip plan summary generated."
    )
    sanitized_warnings: List[str] = []
    for item in [*(working.get("warnings") or []), *guardrail_warnings, *guardrail_errors]:
        cleaned_w = sanitize_untrusted_text(item)
        if cleaned_w and cleaned_w not in sanitized_warnings:
            sanitized_warnings.append(cleaned_w)
    working["warnings"] = sanitized_warnings

    # 7. Final strict Pydantic schema validation & leak check
    validated = FinalTripResponse.model_validate(working)
    dumped = validated.model_dump(mode="json")
    if contains_sensitive_or_trace_leak(dumped):
        raise ValidationError.from_exception_data(
            "FinalTripResponse",
            [{"type": "value_error", "loc": ("summary_text",), "msg": "Sensitive credential or trace leak detected."}],
        )
    return validated, guardrail_warnings, guardrail_errors

