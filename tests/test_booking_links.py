"""Ensure web booking links are authenticated, grounded, and safe."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from types import SimpleNamespace
import asyncio

import pytest
from fastapi.testclient import TestClient

from virasatguide_backend.main import app
from virasatguide_backend.data.database import get_users_collection, get_database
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
    cache = SimpleNamespace(find_one=AsyncMock(return_value=None), update_one=AsyncMock())
    app.dependency_overrides[get_database] = lambda: SimpleNamespace(booking_link_cache=cache)
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.mark.parametrize("path,body", [
    ("/api/v1/travel/transport/booking-links", JOURNEY),
    ("/api/v1/travel/hotels/booking-links", HOTEL),
])
def test_urls_are_only_selected_search_results(client, monkeypatch, path, body):
    """Model-selected indexes resolve to the original results without prices or generated URLs."""
    pages = [{"url": "https://example.org/travel", "title": "Train hotels Delhi Jaipur booking", "snippet": "Booking"}]
    monkeypatch.setattr(booking_links, "find_pages", lambda *args: pages)
    generate = AsyncMock(return_value=booking_links.LinkSelection(indexes=[0, 0]))
    monkeypatch.setattr(booking_links, "generate_json", generate)
    response = client.post(path, json=body)
    assert response.status_code == 200
    assert response.json() == {"urls": ["https://example.org/travel"]}
    assert response.headers["cache-control"] == "private, no-store"
    assert generate.await_args.args[2]["pages"][0]["url"] == pages[0]["url"]


def test_invalid_model_selection_falls_back_and_empty_search_fails(client, monkeypatch):
    """Invalid ranking uses validated search results; no results never produces invented links."""
    monkeypatch.setattr(booking_links, "find_pages", lambda *args: [page("train")])
    monkeypatch.setattr(booking_links, "generate_json", AsyncMock(return_value=booking_links.LinkSelection(indexes=[99])))
    path = "/api/v1/travel/transport/booking-links"
    assert client.post(path, json=JOURNEY).json() == {"urls": [page("train")["url"]]}
    monkeypatch.setattr(booking_links, "find_pages", lambda *args: [])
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


def page(mode, host=None):
    """Create a search fixture whose service and both cities are explicit."""
    return {"url": f"https://{host or mode + '.example'}/delhi-jaipur-{mode}",
            "title": f"Delhi to Jaipur {mode} booking", "snippet": "Check on provider"}


@pytest.mark.parametrize("mode", ["car", "train", "flight", "bus"])
def test_single_mode_keeps_requested_service(client, monkeypatch, mode):
    """Every mode has its own query; even model selection cannot select another service."""
    calls = []
    def search(query, selected, locations):
        calls.append((query, selected, locations))
        return [page(mode), page("flight" if mode != "flight" else "train")]
    monkeypatch.setattr(booking_links, "find_pages", search)
    monkeypatch.setattr(booking_links, "generate_json", AsyncMock(return_value=booking_links.LinkSelection(indexes=[0])))
    response = client.post("/api/v1/travel/transport/booking-links", json={**JOURNEY, "modes": [mode]})
    assert response.json() == {"urls": [page(mode)["url"]]}
    assert len(calls) == 1 and calls[0][1] == mode
    assert booking_links.QUERY_TERMS[mode] in calls[0][0]


def test_all_modes_balanced_with_provider_deduplication(client, monkeypatch):
    """Return one provider per mode before extra results, even if AI ranks only trains."""
    modes = ["car", "train", "flight", "bus"]
    monkeypatch.setattr(booking_links, "find_pages", lambda query, mode, locations: [
        page(mode), page(mode, "www." + mode + ".example"), page(mode, mode + "2.example")])
    monkeypatch.setattr(booking_links, "generate_json", AsyncMock(return_value=booking_links.LinkSelection(indexes=[3, 4, 5])))
    response = client.post("/api/v1/travel/transport/booking-links", json={**JOURNEY, "modes": modes})
    urls = response.json()["urls"]
    assert len(urls) == 5
    assert all(any(f"jaipur-{mode}" in url for url in urls) for mode in modes)
    assert len({booking_links.provider_host(url) for url in urls}) == 5


@pytest.mark.parametrize("failure", [503, 502, 504])
def test_ai_unavailable_uses_search_results(client, monkeypatch, failure):
    """Provider errors do not discard useful validated public pages."""
    from fastapi import HTTPException
    monkeypatch.setattr(booking_links, "find_pages", lambda *args: [page("car")])
    monkeypatch.setattr(booking_links, "generate_json", AsyncMock(side_effect=HTTPException(failure, "Unavailable")))
    assert client.post("/api/v1/travel/transport/booking-links", json={**JOURNEY, "modes": ["car"]}).json() == {"urls": [page("car")["url"]]}


@pytest.mark.parametrize("url,title", [
    ("https://www.bing.com/aclick?route=delhi-jaipur-car", "Delhi Jaipur car booking"),
    ("https://cars.example/jaipur-delhi-car", "Jaipur Delhi car booking"),
    ("https://cars.example/blog/delhi-jaipur-car", "Delhi Jaipur car booking"),
    ("https://cars.example/delhi-jaipur-car?date=2025-12-10", "Delhi Jaipur car booking"),
    ("https://cars.example/2025/delhi-jaipur-car", "Delhi Jaipur car booking"),
    ("https://cars.example/delhi-mumbai-car", "Delhi Mumbai car booking"),
    ("https://flight.example/delhi-jaipur-flight", "Delhi Jaipur flights"),
])
def test_rejects_editorial_stale_unrelated_and_wrong_mode(url, title):
    """A car snippet cannot turn an article, expired route, or flight page into a valid car result."""
    assert not booking_links.useful_page({"url": url, "title": title, "snippet": "car rental"}, "car", ["Delhi", "Jaipur"])


def test_filtered_duckduckgo_results_trigger_bing(monkeypatch):
    """Fallback also runs when the first engine returns irrelevant pages rather than an error."""
    calls = []
    class Search:
        def __init__(self, **kwargs):
            """Ignore network options in this fixture."""
        def text(self, query, **kwargs):
            """Return an irrelevant first engine and a useful second engine."""
            calls.append(kwargs["backend"])
            result = page("flight" if len(calls) == 1 else "car")
            return [{"href": result["url"], "title": result["title"], "body": result["snippet"]}]
    monkeypatch.setattr(booking_links, "DDGS", Search)
    assert booking_links.find_pages("route", "car", ["Delhi", "Jaipur"]) == [page("car")]
    assert calls == ["duckduckgo", "bing"]


def test_partial_mode_failure_keeps_other_results(client, monkeypatch):
    """One timed-out mode must not erase successful mode searches."""
    monkeypatch.setattr(booking_links, "mode_pages", AsyncMock(side_effect=[([], True), ([page("train")], False)]))
    monkeypatch.setattr(booking_links, "generate_json", AsyncMock(return_value=booking_links.LinkSelection()))
    response = client.post("/api/v1/travel/transport/booking-links", json={**JOURNEY, "modes": ["car", "train"]})
    assert response.json() == {"urls": [page("train")["url"]]}


def test_search_timeout_and_failure(client, monkeypatch):
    """All failed searches produce temporary errors without invoking AI."""
    monkeypatch.setattr(booking_links, "mode_pages", AsyncMock(return_value=([], True)))
    generate = AsyncMock()
    monkeypatch.setattr(booking_links, "generate_json", generate)
    assert client.post("/api/v1/travel/transport/booking-links", json=JOURNEY).status_code == 504
    generate.assert_not_awaited()


def test_both_search_engines_unavailable(monkeypatch):
    """Engine failures safely produce no candidate pages."""
    from ddgs.exceptions import DDGSException
    class Search:
        def __init__(self, **kwargs):
            """Accept normal search options."""
        def text(self, *args, **kwargs):
            """Simulate an unavailable search engine."""
            raise DDGSException("down")
    monkeypatch.setattr(booking_links, "DDGS", Search)
    assert booking_links.find_pages("Delhi Jaipur car", "car", ["Delhi", "Jaipur"]) == []


@pytest.mark.parametrize("origin,destination,title,url", [
    ("Banglore", "Mysore", "Bengaluru to Mysuru cab booking", "https://cabs.example/bangalore-mysore-car"),
    ("Bengaluru, Karnataka, India", "Mysuru, Karnataka, India", "Bangalore to Mysore taxi booking", "https://cabs.example/bangalore-mysore-cabs"),
    ("BANGLORE", "MYSURU", "Car booking", "https://cabs.example/bangalore_mysore_car"),
])
def test_city_aliases_accept_real_provider_spellings(origin, destination, title, url):
    """The reported Banglore–Mysore route accepts the city's official and older spellings."""
    candidate = {"url": url, "title": title, "snippet": "Car rental"}
    assert booking_links.useful_page(candidate, "car", [origin, destination])


@pytest.mark.parametrize("url,title", [
    ("https://cabs.example/mysore-bangalore-car", "Mysuru to Bengaluru cab"),
    ("https://cabs.example/bangalore-mangalore-car", "Bengaluru to Mangaluru cab"),
    ("https://cabs.example/bangalore-mysore-flight", "Bengaluru to Mysuru flight"),
])
def test_alias_matching_still_rejects_wrong_routes_and_modes(url, title):
    """Aliases do not permit reverse trips, similarly named cities or the wrong service."""
    assert not booking_links.useful_page({"url": url, "title": title, "snippet": ""}, "car", ["Banglore", "Mysore"])


def test_misspelled_route_uses_canonical_search_query(client, monkeypatch):
    """Normalize only known city aliases in the query and preserve the original input contract."""
    calls = []
    candidate = {"url": "https://cabs.example/bangalore-mysore-car", "title": "Bengaluru to Mysuru cab booking", "snippet": ""}
    def search(query, mode, locations):
        """Capture the query and return the provider's alternative spelling."""
        calls.append(query)
        return [candidate]
    monkeypatch.setattr(booking_links, "find_pages", search)
    monkeypatch.setattr(booking_links, "generate_json", AsyncMock(return_value=booking_links.LinkSelection(indexes=[0])))
    body = {**JOURNEY, "origin": {"label": "banglore"}, "destination": {"label": "mysore"}, "modes": ["car"]}
    response = client.post("/api/v1/travel/transport/booking-links", json=body)
    assert response.status_code == 200 and response.json() == {"urls": [candidate["url"]]}
    assert calls == ["bangalore to mysore car rental taxi booking"]



def test_public_cache_reuses_aliases_and_avoids_web_outage(monkeypatch):
    """Fresh validated cached pages satisfy the same route despite a search outage."""
    candidate = {"url": "https://cabs.example/bangalore-mysore-car", "title": "Bangalore to Mysore cab", "snippet": ""}
    cache = SimpleNamespace(find_one=AsyncMock(return_value={"pages": [candidate]}), update_one=AsyncMock())
    search = AsyncMock(side_effect=RuntimeError("must not search"))
    monkeypatch.setattr(booking_links, "mode_pages", search)
    result = asyncio.run(booking_links.cached_mode_pages("query", "car", ["Banglore", "Mysuru"], SimpleNamespace(booking_link_cache=cache)))
    assert result == ([candidate], False)
    search.assert_not_awaited()
    assert "$gt" in cache.find_one.await_args.args[0]["expires_at"]


def test_cache_writes_only_successful_validated_pages(monkeypatch):
    """No empty or failed search is persisted; cached public pages expire after six hours."""
    cache = SimpleNamespace(find_one=AsyncMock(return_value=None), update_one=AsyncMock())
    database = SimpleNamespace(booking_link_cache=cache)
    search = AsyncMock(return_value=([page("train")], False))
    monkeypatch.setattr(booking_links, "mode_pages", search)
    asyncio.run(booking_links.cached_mode_pages("query", "train", ["Delhi", "Jaipur"], database))
    saved = cache.update_one.await_args.args[1]["$set"]
    assert saved["pages"] == [page("train")]
    assert saved["expires_at"] - saved["retrieved_at"] == timedelta(hours=6)
    cache.update_one.reset_mock()
    search.return_value = ([], True)
    assert asyncio.run(booking_links.cached_mode_pages("query", "train", ["Delhi", "Jaipur"], database)) == ([], True)
    cache.update_one.assert_not_awaited()


def test_cache_errors_do_not_discard_live_results(monkeypatch):
    """Cache read/write failures remain nonfatal and expose no storage details."""
    from pymongo.errors import PyMongoError
    cache = SimpleNamespace(find_one=AsyncMock(side_effect=PyMongoError("private")), update_one=AsyncMock(side_effect=PyMongoError("private")))
    monkeypatch.setattr(booking_links, "mode_pages", AsyncMock(return_value=([page("car")], False)))
    assert asyncio.run(booking_links.cached_mode_pages("query", "car", ["Delhi", "Jaipur"], SimpleNamespace(booking_link_cache=cache))) == ([page("car")], False)


def test_cache_revalidates_urls_and_separates_routes(monkeypatch):
    """Unsafe or wrong-mode cached data is discarded; route and service keys remain distinct."""
    cache = SimpleNamespace(find_one=AsyncMock(return_value={"pages": [page("flight")]}), update_one=AsyncMock())
    search = AsyncMock(return_value=([], False))
    monkeypatch.setattr(booking_links, "mode_pages", search)
    keys = []
    for locations, mode in [(["Delhi", "Jaipur"], "car"), (["Jaipur", "Delhi"], "car"), (["Delhi", "Jaipur"], "bus")]:
        asyncio.run(booking_links.cached_mode_pages("query", mode, locations, SimpleNamespace(booking_link_cache=cache)))
        keys.append(cache.find_one.await_args.args[0]["_id"])
    assert len(set(keys)) == 3 and search.await_count == 3


@pytest.mark.parametrize("departure", ["28-Jan-2025", "01-Sep-25"])
def test_named_month_date_urls_are_rejected(departure):
    """Do not reuse a past journey URL whose date is not in ISO format."""
    candidate = {"url": "https://buses.example/bangalore-to-mysore-bus?onward=" + departure,
                 "title": "Bengaluru to Mysuru bus booking", "snippet": ""}
    assert not booking_links.useful_page(candidate, "bus", ["Banglore", "Mysore"])
