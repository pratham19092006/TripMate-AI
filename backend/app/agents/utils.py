import re
from typing import Any, Mapping, Optional, Tuple

from app.services.places.base import BasePlacesAdapter
from app.services.places.models import PlaceCoordinates

_PAREN_CODE_RE = re.compile(r"\s*\([A-Za-z0-9]{2,5}\)\s*$")
_SECRET_QUERY_RE = re.compile(r"(api_key|apiKey|access_key|token)=([^&\s]+)", re.IGNORECASE)


def normalize_destination_name(raw_destination: str) -> str:
    """Clean destination string by stripping trailing airport/station codes."""
    cleaned = " ".join(str(raw_destination).strip().split())
    cleaned = _PAREN_CODE_RE.sub("", cleaned).strip()
    if len(cleaned) < 2:
        raise ValueError(f"Invalid destination '{raw_destination}'.")
    return cleaned


def sanitize_secret_message(message: str) -> str:
    """Redact API keys/tokens from query strings in error messages."""
    return _SECRET_QUERY_RE.sub(r"\1=[REDACTED]", message)


async def resolve_destination_location(
    state: Mapping[str, Any],
    adapter: BasePlacesAdapter,
    destination_name: str,
) -> Tuple[Optional[PlaceCoordinates], Optional[str], Optional[str]]:
    """Resolve destination coordinates or place_id without duplicate geocoding.

    Returns (coordinates, place_id_filter, attribution).
    """
    raw_lat = state.get("destination_lat")
    raw_lon = state.get("destination_lon")
    if isinstance(raw_lat, (int, float)) and isinstance(raw_lon, (int, float)):
        return PlaceCoordinates(latitude=float(raw_lat), longitude=float(raw_lon)), None, None

    # Reuse coordinates already resolved by HotelResearchAgent if present in TripState
    hotel_state = state.get("hotel_research")
    if isinstance(hotel_state, Mapping):
        loc = hotel_state.get("search_location")
        if isinstance(loc, Mapping):
            h_lat = loc.get("latitude")
            h_lon = loc.get("longitude")
            if isinstance(h_lat, (int, float)) and isinstance(h_lon, (int, float)):
                return (
                    PlaceCoordinates(latitude=float(h_lat), longitude=float(h_lon)),
                    None,
                    hotel_state.get("attribution"),
                )

    place_id_filter = state.get("destination_place_id")
    if isinstance(place_id_filter, str) and place_id_filter.strip():
        return None, place_id_filter.strip(), None

    geocoded = await adapter.geocode_location(destination_name)
    if geocoded is None:
        return None, None, None
    return geocoded.coordinates, None, geocoded.attribution

