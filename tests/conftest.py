import pytest

from zilcho_forge import guard, review
from zilcho_forge.accounts import User

_TESTER = User(id=0, username="tester", name="Tester", role="super")


@pytest.fixture(autouse=True)
def _signed_in(request, monkeypatch):
    """Tests of the app's other parts run as a signed-in admin; tests of sign-in itself are
    marked real_sign_in."""
    if not request.node.get_closest_marker("real_sign_in"):
        monkeypatch.setattr(guard, "authenticate", lambda request: _TESTER)


@pytest.fixture(autouse=True)
def _no_review_status_cache(monkeypatch):
    """Readiness checks are cached for a minute in production; tests see changes at once."""
    monkeypatch.setattr(review, "STATUS_TTL", 0.0)
    review.invalidate_status_cache()
