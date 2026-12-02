# Booking-link and inventory verification — 2026-12-02

## Booking-link implementation

Each transport mode is searched independently. Selection requires matching service and city evidence, rejects stale dated URLs, editorial pages, search advertising redirects and explicit reverse routes, deduplicates provider domains, and balances the requested modes up to five results. Hotel links use the same filtering and fallback. Optional AI ranking never creates URLs; validated deterministic selection is used when ranking fails or selects nothing. There are no API response or capability-field changes.

## Automated verification

`uv run pytest -q -rs --tb=short`: **270 passed, 2 skipped**. The skipped opt-in tests require an isolated local Mongo instance and, for one test, a frontend snapshot; they were not exercised in this run.

`tests/test_booking_links.py`: **32 passed**, covering car/train/flight/bus independently, all-mode coverage, provider deduplication, authentication, validation, unsafe URLs, article/stale/wrong-mode/reverse-route rejection, DuckDuckGo-to-Bing fallback, empty results, search failures/timeouts, partial successes, and AI failures/invalid selections.

`uv build --all-packages`: backend and AI-agent source distributions and wheels built successfully. `git diff --check` passed.

## Real web-search checks

Real searches returned matching provider pages for Delhi–Jaipur transport and Jaipur hotels in individual checks. Search-engine availability is intermittent: some subsequent requests produced no qualifying pages. Search success is not guaranteed; 503/504 responses must remain retryable. No fare, availability, or price was inferred from those pages.

## Inventory verification and blocker

No authorized inventory account, credentials, or commercial feed has been supplied. Provider registries remain empty; no adapter is claimed as integrated. All four transport modes and every hotel market remain booking-links-only. No live quotes or fuel/toll estimates are returned. The existing search-adapter tests verify readiness gating, route/mode coverage, prices/currency, safe booking hosts, timestamps/expiry, ownership and partial failures using fixtures; these are not authenticated real-provider tests.

The owner must supply an approved provider and API access before real inventory can be implemented and verified. Existing capability flags remain unchanged. A partial-mode coverage extension must be agreed before an inventory rollout.

## Deployment verification

Vercel deployed commit `5dac1b2378a53fbb62a1fd11394b308b3d698f92` successfully to `https://virasatguide-backend-epsu.vercel.app`. Checks completed at `2026-12-02T09:35:57.957095+00:00` with disposable password-authenticated accounts and a departure 30 days ahead; hotel searches covered two travelers, one room, and three nights. Both test accounts were removed from MongoDB afterward.

| Production check | Result |
| --- | --- |
| Register, login, authenticated profile | Passed |
| Car-only links | 200, five car/cab pages |
| Train-only links | 200, five train pages |
| Flight-only links | 200, four flight pages |
| Bus-only links | 200, five bus pages |
| All four modes | 200 in both runs; each had partial coverage (one lacked train pages, the next lacked bus pages) |
| Jaipur hotel links | Initial 503; retry 200 with four hotel pages |
| Confirmed transport/hotel searches | 200, explicit unavailable status and no offers |
| Missing authentication / invalid mode | 401 / 422 |
| Capability flags | transport_search=false, hotel_search=false, extended_planning=true, profile_onboarding=true |
| Disposable test-account cleanup | Passed for both accounts |

These checks demonstrate usable booking-page discovery, not live inventory integration or guaranteed search availability. Free web engines can omit a mode or temporarily return no usable hotel pages. The existing URLs-only contract cannot communicate which modes are missing: the frontend should keep **Check on provider** labels and allow retries after temporary errors. No frontend files or production secrets were changed.

## Files changed

- `src/virasatguide_backend/travel/booking_links.py`: independent service searches, relevance filtering, timeout handling, balanced selection and safe ranking fallback.
- `tests/test_booking_links.py`: focused regression tests.
- `src/virasatguide_backend/travel/README.md`: folder flow documentation.
- `docs/travel-api.md`: exact unchanged contracts, selection behavior and provider-access requirements.
- `docs/booking-links-verification.md`: automated and production evidence, limitations and remaining blocker.

## Follow-up: Banglore to Mysore

The reported route exposed an exact-spelling filter: a request for Banglore could reject pages using Bangalore or Bengaluru; Mysore could reject Mysuru pages. Explicit city aliases now normalize the search query and match provider evidence while preserving the original request. Word boundaries still exclude similarly named cities; direction and mode checks remain enforced. Mode detection no longer classifies services from the provider hostname.

Full regression suite after this fix: **277 passed, 2 skipped** (the same opt-in integration checks described above). Booking-link tests at that stage: **39 passed**. Production car links returned 200 for the exact `banglore` → `mysore` spelling, but bus/hotel searches still experienced intermittent upstream failures. A six-hour MongoDB cache was therefore added for actual successful, validated public searches. It is keyed by normalized route/mode, ignores expired entries, revalidates URLs, stores no failed searches or user identities, and tolerates cache read/write failures. Startup creates the TTL index automatically; no manual data migration or secrets are needed.

### Cache-backed production verification

The cache-backed backend (`30aa84512e1887559ab35e494dd08a4e1208e706`) deployed successfully. At `2026-12-02T10:20:30.250892+00:00`, signed-in production requests used the exact `banglore` → `mysore` labels and dates 30 days ahead. The public cache was warmed using real pages observed during this session's searches, including earlier successful searches; no booking URLs or page titles were invented. Explicit India/Karnataka label variants reuse the same observed pages under separate normalized keys.

| Exact-route production check | Result |
| --- | --- |
| Car only | 200, three cab/car pages |
| Train only | 200, five train pages |
| Flight only | 200, five flight pages; route availability remains unverified |
| Bus only | 200, four bus pages |
| All modes | 200, five links covering all four requested modes |
| Mysore hotels | 200, five hotel pages |
| Confirmed inventory searches | 200, unavailable; inventory capability flags remain false |
| Authentication / invalid mode | 401 / 422 |
| Disposable account cleanup | Passed |

Full regression suite including cache and named-month stale-date handling: **283 passed, 2 skipped**; booking-link tests: **45 passed**. Cache tests cover expiry-query enforcement, six-hour writes, rejection of failed/empty searches, URL revalidation, route/mode separation, and nonfatal storage failures. Lifecycle tests verify the automatic TTL index.

This fixes the reported spelling rejection and lets repeat requests use actual observed results during search outages. It does not guarantee a first-time search succeeds, does not create real inventory, and does not establish a route's availability. The URLs-only response contract and existing capability fields remain unchanged. No frontend changes are required.
