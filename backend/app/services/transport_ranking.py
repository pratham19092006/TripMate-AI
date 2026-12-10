import math
import re
from typing import Literal, Optional, Tuple

AvailabilityClass = Literal["available", "rac", "unknown", "waitlist", "unavailable"]

# Compiled generalized patterns (no hardcoded carriers, trains, or routes)
_UNAVAILABLE_RE = re.compile(
    r"(?:\bnot[\s_-]*available\b|\bunavailable\b|\bno[\s_-]*seats?\b|\bno[\s_-]*room\b|"
    r"\bsold[\s_-]*out\b|\bregret\b|\bcancelled\b|\bcanceled\b|\bdeparted\b|"
    r"\bnot[\s_-]*running\b|\bclosed\b|\bfull\b|\bn/?a\b|\b0\s*seats?\b)",
    re.IGNORECASE,
)
_WAITLIST_RE = re.compile(
    r"\b(?:gnwl|rlwl|pqwl|tqwl|ckwl|wl|waitlist(?:ed)?)(?:[\s/_-]*\d+)?\b",
    re.IGNORECASE,
)
_RAC_RE = re.compile(r"\brac(?:[\s/_-]*\d+)?\b", re.IGNORECASE)
_AVAILABLE_WORD_RE = re.compile(
    r"\b(?:available|avl|curr(?:ent)?[\s_-]*avbl|cnf|confirmed|confirm|open|in[\s_-]*stock)\b",
    re.IGNORECASE,
)
_POSITIVE_SEATS_RE = re.compile(r"\b([1-9]\d*)\s*seat(?:s|\(s\))?\b", re.IGNORECASE)


def normalize_positive_price(raw_price: Optional[float]) -> Optional[float]:
    """Return finite positive numeric fare or None when unavailable/invalid."""
    if raw_price is None or isinstance(raw_price, bool):
        return None
    try:
        val = float(raw_price)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val <= 0.0:
        return None
    return val


def classify_availability_status(status: Optional[str]) -> AvailabilityClass:
    """Classify any provider availability string into generalized booking tiers."""
    if not status or not str(status).strip():
        return "unknown"

    text = str(status).strip()
    if _UNAVAILABLE_RE.search(text):
        return "unavailable"
    if _RAC_RE.search(text):
        return "rac"
    if _WAITLIST_RE.search(text):
        return "waitlist"
    if _AVAILABLE_WORD_RE.search(text) or _POSITIVE_SEATS_RE.search(text):
        return "available"
    return "unknown"


def availability_tier_for_option(
    mode: str,
    price: Optional[float],
    availability_status: Optional[str],
) -> int:
    """Map mode, fare, and seat availability onto a unified priority tier (lower is better).

    Priced available options always come first. Options marked NOT AVAILABLE, SOLD OUT,
    0 seats, or missing a fare (`Unavailable`) are always pushed last so minimum-fare
    unavailable options are skipped in favor of genuinely available alternatives.
    """
    valid_price = normalize_positive_price(price)
    avail = classify_availability_status(availability_status)
    mode_norm = (mode or "").strip().lower()

    if valid_price is not None:
        if avail == "available":
            return 0
        if avail == "unknown":
            # On rail/bus where providers explicitly return availability statuses alongside
            # checked trains, prefer explicitly confirmed "AVAILABLE" over unchecked "unknown";
            # on commercial flights, missing seats_remaining simply means seats are open.
            return 2 if mode_norm == "train" else 0
        if avail == "rac":
            return 1
        if avail == "waitlist":
            return 3
        return 4  # unavailable seats despite having a quoted minimum price

    # Unpriced / "Unavailable" fare is strictly pushed behind all priced options
    return 6 if avail == "unavailable" else 5


def transport_option_rank_key(
    mode: str,
    price: Optional[float],
    availability_status: Optional[str],
    original_index: int = 0,
) -> Tuple[int, float, int]:
    """Return a deterministic sort key `(tier, sort_price, original_index)`."""
    valid_price = normalize_positive_price(price)
    tier = availability_tier_for_option(mode, valid_price, availability_status)
    sort_price = valid_price if valid_price is not None else float("inf")
    return (tier, sort_price, original_index)
