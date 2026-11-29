"""Ensure web booking links are authenticated, grounded, and safe."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from virasatguide_backend.main import app
from virasatguide_backend.data.database import get_users_collection
from virasatguide_backend.routes.auth import get_current_user
from virasatguide_backend.travel import booking_links

START = str((datetime.now(timezone.utc) + timedelta(days=20)).date())
END = str((datetime.now(timezone.utc) + timedelta(days=22)).date())
JOURNEY = {"origin": {"label": "Delhi"}, "destination": {"label": "Jaipur"},
           "departure_date": START, "modes": ["train"]}
HOTEL = {"destination": "Jaipur", "check_in": START, "check_out": END}


@pytest.fixture
def client():
    """Provide a signed-in caller and clear dependency overrides after testing."""
    app.dependency_overrides[get_current_user] = lambda: {"username": "traveler"}
    app.dependency_overrides[get_users_collection] = lambda: object()
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.mark.parametrize("path,body", [
    ("/api/v1/travel/transport/booking-links", JOURNEY),
    ("/api/v1/travel/hotels/booking-links", HOTEL),
])
def test_urls_are_only_selected_search_results(client, monkeypatch, path, body):
    """Model-selected indexes resolve to the original results without prices or generated URLs."""
    pages = [{"url": "https://example.org/travel", "title": "Travel", "snippet": "Booking"}]
    monkeypatch.setattr(booking_links, "find_pages", lambda _: pages)
    generate = AsyncMock(return_value=booking_links.LinkSelection(indexes=[0, 0]))
    monkeypatch.setattr(booking_links, "generate_json", generate)
    response = client.post(path, json=body)
    assert response.status_code == 200
    assert response.json() == {"urls": ["https://example.org/travel"]}
    assert response.headers["cache-control"] == "private, no-store"
    assert generate.await_args.args[2]["pages"][0]["url"] == pages[0]["url"]


def test_rejects_invalid_model_index_and_search_failure(client, monkeypatch):
    """Bad model indexes and missing search results never produce invented links."""
    monkeypatch.setattr(booking_links, "find_pages", lambda _: [{"url": "https://example.org", "title": "", "snippet": ""}])
    monkeypatch.setattr(booking_links, "generate_json", AsyncMock(return_value=booking_links.LinkSelection(indexes=[1])))
    path = "/api/v1/travel/transport/booking-links"
    assert client.post(path, json=JOURNEY).status_code == 502
    monkeypatch.setattr(booking_links, "find_pages", lambda _: [])
    assert client.post(path, json=JOURNEY).status_code == 503


def test_auth_and_input_validation(client):
    """Require a signed-in account and the same valid journey fields as search."""
    assert client.post("/api/v1/travel/transport/booking-links", json={}).status_code == 422
    app.dependency_overrides.pop(get_current_user)
    assert client.post("/api/v1/travel/transport/booking-links", json=JOURNEY).status_code == 401


@pytest.mark.parametrize("url", [
    "http://example.org", "javascript:alert(1)", "https://user:pass@example.org/",
    "https://example.org/?api_key=secret", "https://127.0.0.1/", "https://localhost/",
    "https://service.internal/", "https://example.org/\nunsafe",
])
def test_rejects_unsafe_urls(url):
    """Never return a local, credential-bearing, malformed, or insecure link."""
    assert booking_links.public_url(url) is None


def test_bing_fallback_filters_results(monkeypatch):
    """Retry the second search engine and exclude duplicate and unsafe pages."""
    from ddgs.exceptions import DDGSException

    class Search:
        def __init__(self, **kwargs):
            pass

        def text(self, query, **kwargs):
            if kwargs["backend"] == "duckduckgo":
                raise DDGSException("unavailable")
            return [{"href": "http://unsafe.example/", "title": "bad", "body": ""},
                    {"href": "https://example.org/book", "title": "Book", "body": "Travel"},
                    {"href": "https://example.org/book", "title": "duplicate", "body": ""}]

    monkeypatch.setattr(booking_links, "DDGS", Search)
    assert [p["url"] for p in booking_links.find_pages("test")] == ["https://example.org/book"]
