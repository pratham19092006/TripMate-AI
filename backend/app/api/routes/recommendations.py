from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.schemas.profile import validate_profile_id
from app.schemas.recommendations import RecommendationRequest, RecommendationResponse
from app.services.profile_store import (
    BaseTravelProfileStore,
    ProfileNotFoundError,
    get_travel_profile_store,
)
from app.services.recommendations import (
    PersonalizedRecommendationService,
    RecommendationOwnershipError,
    ReferencedTripNotFoundError,
)
from app.services.trip_store import BaseTripStore, get_trip_store

router = APIRouter(prefix="/api/recommendations", tags=["recommendations"])


def get_rec_profile_store_dep() -> BaseTravelProfileStore:
    """Dependency returning configured user travel profile repository."""
    return get_travel_profile_store()


def get_rec_trip_store_dep() -> BaseTripStore:
    """Dependency returning configured saved trip repository."""
    return get_trip_store()


def get_recommendation_service(
    profile_store: BaseTravelProfileStore = Depends(get_rec_profile_store_dep),
    trip_store: BaseTripStore = Depends(get_rec_trip_store_dep),
) -> PersonalizedRecommendationService:
    """Dependency returning deterministic personalized recommendation engine."""
    return PersonalizedRecommendationService(
        profile_store=profile_store,
        trip_store=trip_store,
    )


@router.post(
    "",
    response_model=RecommendationResponse,
    status_code=status.HTTP_200_OK,
)
async def generate_personalized_recommendations(
    payload: RecommendationRequest,
    service: PersonalizedRecommendationService = Depends(get_recommendation_service),
) -> RecommendationResponse:
    """Generate personalized destination, activity, accommodation, and suitability recommendations.

    Explicit values in the current request take priority over saved Travel Profile defaults.
    """
    try:
        return await service.recommend(payload)
    except ProfileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ReferencedTripNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except RecommendationOwnershipError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc


@router.get(
    "/profile/{profile_id}",
    response_model=RecommendationResponse,
    status_code=status.HTTP_200_OK,
)
async def get_profile_recommendations(
    profile_id: str,
    destination: Optional[str] = Query(default=None, max_length=120),
    include_accommodations: bool = Query(default=True),
    include_activities: bool = Query(default=True),
    max_results_per_category: int = Query(default=6, ge=1, le=20),
    service: PersonalizedRecommendationService = Depends(get_recommendation_service),
) -> RecommendationResponse:
    """Generate personalized recommendations anchored to an existing Travel Profile ID."""
    try:
        validated_pid = validate_profile_id(profile_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    request_payload = RecommendationRequest(
        profile_id=validated_pid,
        destination=destination,
        include_accommodations=include_accommodations,
        include_activities=include_activities,
        max_results_per_category=max_results_per_category,
    )
    try:
        return await service.recommend(request_payload)
    except ProfileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc

