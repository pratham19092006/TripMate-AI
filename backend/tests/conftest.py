import pytest

from app.main import app


@pytest.fixture(autouse=True)
def reset_app_rate_limiter_between_tests():
    """Ensure API sliding-window rate limits never bleed across unrelated test cases."""
    limiter = getattr(app.state, "rate_limiter", None)
    if limiter is not None and hasattr(limiter, "reset"):
        limiter.reset()
    yield
    limiter = getattr(app.state, "rate_limiter", None)
    if limiter is not None and hasattr(limiter, "reset"):
        limiter.reset()

