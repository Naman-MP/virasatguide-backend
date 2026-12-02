# Travel API

Travel endpoints run under `/api/v1/travel` and require the same login used for story generation, except public `GET /capabilities` and `GET /places/suggest`. Use the bearer token returned by `POST /auth/login`, or the Google login cookie from the configured frontend. Local Swagger is at http://127.0.0.1:8000/docs.

## Authentication quick index

- `GET /auth/google/continue`: the new single Google sign-in/signup entry point.
- `GET /auth/me`: public account fields and onboarding status.
- `PUT /auth/profile`: authenticated profile onboarding; birth date is optional.
- `PUT /auth/credentials`: first-time username/password setup on the signed-in Google account.
- `GET /auth/me` also returns `login_username` and `credentials_set`; credential setup and personal onboarding are independent. See [the current frontend contract and migration guide](frontend-contract.md).
- Existing password and Google login/signup endpoints remain available.

## Architecture

```text
FastAPI travel router
  |
  +-- Tour sessions --> existing monument story service --> MongoDB catalogue + cached story
  |      |
  |      +-- question --> retrieve relevant passages --> LangChain + Vultr JSON answer --> session history
  |
  +-- Trip plans --> catalogue + DuckDuckGo/Bing snippets --> LangChain + Vultr JSON itinerary
  |      |
  |      +-- validate days, schedule, citations --> calculate costs --> MongoDB trip_plans
  |
  +-- PDF download --> read the saved plan --> ReportLab --> application/pdf
```

Files in `src/virasatguide_backend/travel/`:

- `router.py` exposes the endpoints and handles ownership, storage and concurrent questions.
- `schemas.py` defines and validates every input, model response and API response.
- `llm.py` uses LangChain and Vultr chat with a response schema and Pydantic validation. The narration chain shares the same model client.
- `retrieval.py` splits the monument reference, generated story and research snippets into overlapping passages. A simple count of shared words selects four relevant passages for each question. It uses recent questions to resolve follow-ups such as "Why was it built?".
- `planner.py` researches the destination, generates itinerary cards, validates references, place names and schedules, allows one correction attempt, and computes totals.
- `pdf.py` lays out the saved itinerary with a budget summary, daily cards, practical notes, source references and page numbers.

The existing story route and tour sessions now share `services/stories.py`. The story route retains its request and response format.

## Setup

Set the backend environment variable `VULTR_INFERENCE_API_KEY` for local runs and Vercel Production. The backend also accepts the mixed-case spelling `VULTr_INFERENCE_API_KEY`. Run `uv sync` locally.

Stories, questions and itineraries use `qwen3.8-flash-next` through LangChain. Questions and plans request structured output and validate it locally. Audio uses `qwen3-tts-12hz-1.7b`, voice `aiden`, and MP3 output. Both use the same Vultr Inference key. See the [model catalog](https://api.vultrinference.com/docs/models) and [speech API](https://api.vultrinference.com/docs/reference/create-speech).

Chat requests allow 60 seconds per provider call. Itinerary validation may make a second call to repair an invalid draft. Cached stories and saved plans can be read without generating them again. Validate provider configuration with an authenticated story and audio request after deployment.

## Endpoints

| Method | Path | Result |
| --- | --- | --- |
| GET | `/capabilities` | Public operational readiness flags |
| GET | `/places/suggest?q=jaip` | Public worldwide city suggestions from Open-Meteo/GeoNames |
| POST | `/transport/search` | Authenticated transport search; unavailable until a licensed adapter is ready |
| POST | `/hotels/search` | Authenticated hotel comparison; unavailable until a licensed adapter is ready |
| POST | `/tour-sessions` | Start a private session for a monument, generating its story if needed |
| GET | `/tour-sessions/{session_id}` | Read the story and the last 3 question/answer pairs |
| POST | `/tour-sessions/{session_id}/questions` | Ask a grounded follow-up and save the answer |
| POST | `/plans` | Generate and save a trip plan |
| GET | `/plans/{plan_id}` | Fetch the exact saved itinerary cards |
| GET | `/plans/{plan_id}/pdf` | Download the saved plan as PDF |

All paths in the table are relative to `/api/v1/travel`. IDs are UUID strings, except numeric catalogue `monument_id`. Unknown resources and another user's resources both return 404.

### 1. Start a tour

Send this to `POST /api/v1/travel/tour-sessions`:

```json
{"monument_id": 3}
```

The response contains `session_id`, `monument_id`, `monument_name`, `story`, `created_at`, and `history`. MongoDB stores a snapshot of the story and its supporting passages in `tour_sessions`. Later changes to a monument do not silently change an existing tour's context.

### 2. Ask a follow-up

Send this to `POST /api/v1/travel/tour-sessions/{session_id}/questions`:

```json
{
  "question": "Who built this monument and why?",
  "request_id": "8c8fa0c8-52ad-4f49-9119-96b3934438e8"
}
```

The response contains `request_id`, `question`, `answer`, `supported`, `evidence`, and `created_at`. Each evidence item has an `id`, `title`, `text`, `kind`, and optional `url`.

`request_id` is optional. Generate a new UUID for a new question and reuse it for retries. Repeating an ID with the same question returns its saved answer while that question is within the last 3 history entries. Older question/answer pairs are removed from MongoDB atomically when a new answer is saved. Reusing the ID with a different question returns 409. Simultaneous questions use a version check, so one may return 409 and can be retried without losing the other answer. The frontend should send one question at a time per session.

When the model cannot support an answer from the retrieved context, the response sets `supported=false`, returns a short refusal, and includes no citations. Citation IDs are checked against the retrieved passages. This improves grounding, but a generated story and search snippets are not independently verified historical sources. No new web request is made for each question.

### 3. Generate a trip plan

The smallest valid request to `POST /api/v1/travel/plans` is:

```json
{"destination": "Agra"}
```

A fuller request is:

```json
{
  "destination": "Agra",
  "city": "Agra",
  "area": "Taj Ganj",
  "location": {"latitude": 27.1751, "longitude": 78.0421},
  "days": 2,
  "travelers": 2,
  "budget": 6000,
  "currency": "INR",
  "interests": ["heritage", "local food"]
}
```

Defaults are 1 day, 1 traveler and INR. Budget is optional, expressed in whole currency units for the entire trip and all travelers. A budget of zero is valid. The API accepts 1-7 days and 1-20 travelers. To change budget or preferences, create another plan with the revised request.

Each returned day contains a title, stop cards, transport cost, accommodation cost and a server-calculated total. Every stop includes its name, area, morning/afternoon/evening slot, duration, estimated cost, description and evidence IDs. The backend adds those amounts to compute `estimated_total` and sets `budget_status` to `not_set`, `within_budget` or `over_budget`. It reports an over-budget result honestly.

Destination, city, area and optional coordinates guide web search. The current catalogue has no reliable coordinates, so exact distance filtering and route distances are not computed. `proximity_status` reports `destination_search`, `area_search` or `coordinates_unverified`. Prices, opening hours, availability and proximity require confirmation. Search failure falls back to catalogue entries for the city; if neither source is available, the API returns 503.

### 4. Download the PDF

Call `GET /api/v1/travel/plans/{plan_id}/pdf` with the same authentication. It returns `application/pdf` with an attachment filename. In a browser, fetch it with the bearer token or credentials, check the HTTP status and content type, then turn the successful response into a Blob for download. Error responses are JSON and should be displayed as errors.

The PDF uses the saved itinerary and makes no new model or search calls. It uses embedded Latin fonts, currency codes such as INR, escaped text, wrapping cards and automatic page breaks. The current PDF design targets English and Latin-script content; complex Indic-script shaping needs a dedicated font/shaping extension.

## Errors

- 401 means login is missing, expired or invalid.
- 404 means the monument, session or saved plan was not found for this user.
- 409 means concurrent session changes or a reused question ID.
- 422 means invalid input, including blank fields, invalid UUIDs, coordinates or negative budgets.
- 502 means invalid model output, a provider refusal, invented evidence IDs, missing days or an invalid schedule.
- 503 means MongoDB, configured AI providers or destination evidence is unavailable.
- 504 means no provider succeeded and the final provider call timed out.

## Storage and limits

`tour_stories` uses Vultr-specific cache keys based on monument and model identity. Existing historical cache records stay in MongoDB. Generate a story under the new provider before requesting its audio. `tour_sessions` stores private context snapshots and the last 3 Q&A pairs. `trip_plans` stores each private plan, its inputs, sources, warnings and calculated totals. MongoDB's native `_id` index handles session and plan UUID lookups. Failed model calls are not saved as successful answers or plans. Sessions and plans currently have no automatic expiry.

## Verification

```sh
uv run pytest -q
```

The suite exercises authentication, ownership, retrieval, retry IDs, concurrent writes, validation, search fallback, budget arithmetic, model failures, binary PDF responses and long multipage output.


For the frontend, keep the returned `session_id` and `plan_id` to load those resources later. Requests and response fields are unchanged by provider selection. Use `Authorization: Bearer <token>` for password login; cookie-based Google login needs `credentials: "include"` on fetch calls. Check response status before reading JSON or downloading a PDF. Frontend requests use the backend API and never send the Vultr key.


## Unified Google authentication and traveler onboarding

`GET /auth/google/continue` starts the single **Continue with Google** flow. Navigate the browser to this backend URL; do not fetch the Google authorization redirect with JavaScript. Google state, nonce, signatures, issuer, audience and PKCE checks remain handled by Authlib. A verified identity signs in an existing account or creates a new Google account safely. Password accounts are never linked by matching email. Existing `/auth/google/login` (existing users only), `/signup`, `/callback`, password registration/login and logout remain available.

After the callback returns to the configured frontend, call `GET /auth/me` with `credentials: "include"`. If `onboarding_completed` is false, collect the traveler's actual information and call authenticated `PUT /auth/profile`:

```json
{"full_name":"Your submitted name","date_of_birth":"2000-01-01","gender":"prefer_not_to_say"}
```

These values illustrate the schema only. The backend does not fill in a sample person's identity. Profile fields are stored in MongoDB, not localStorage. `full_name` is trimmed and must have 1-120 characters. Birth dates are optional. An omitted birth date preserves an existing value; explicit null clears it. A supplied birth date requires exact YYYY-MM-DD and a valid calendar date between 1900-01-01 and today in UTC. Gender accepts `male`, `female`, `non_binary`, `other`, and `prefer_not_to_say`; omitted or null gender means `prefer_not_to_say`. A valid full name completes personal onboarding even without a birth date; the client cannot submit `onboarding_completed`, a username or another user's ID.

Both profile endpoints return this public shape (nullable fields use JSON null):

```json
{
  "_id":"account-id",
  "username":"stable-account-key",
  "login_username":null,
  "credentials_set":false,
  "full_name":null,
  "date_of_birth":null,
  "gender":"prefer_not_to_say",
  "onboarding_completed":false,
  "name":null,
  "email":null,
  "google_sub":null
}
```

`name`, email and stable Google subject are included when available. Legacy `_id`, username, name and email fields remain. Password hashes, provider credentials and authentication tokens are never included in profiles. Writes use the authenticated account ID and cookie writes require an explicitly trusted frontend Origin. Local development permits both localhost:5173 and 127.0.0.1:5173; production retains the configured frontend and the existing production Origin. Production CORS now also permits PUT. Responses use private/no-store caching.

## Transport search

Authenticated `POST /api/v1/travel/transport/search` accepts:

```json
{
  "origin":{"label":"Bengaluru, India"},
  "destination":{"label":"Jaipur, India"},
  "stops":[{"label":"Hyderabad, India"}],
  "departure_date":"2026-12-10",
  "return_date":"2026-12-15",
  "travelers":2,
  "modes":["car","train","flight","bus"],
  "currency":"INR"
}
```

Location labels support worldwide manual entry and have 1-200 characters. Stops are ordered and limited to six. Adjacent duplicate locations are rejected; a route that returns to its origin through other stops is allowed. Dates must use YYYY-MM-DD; departure must be today (UTC) or later. Return is nullable for one-way travel and cannot precede departure. Travelers must be an integer 1-20. Modes must be a nonempty distinct subset of car/train/flight/bus. Car means supported car-rental inventory; this is not an invented fuel-cost or driving-time quote. Currency must be an uppercase ISO 4217 code.

Exact top-level response fields: `search_id` (UUID), `status`, `searched_at` (timezone-aware ISO timestamp), `currency`, `results`, `unavailable_modes`, `warnings`.

Each result has `id` (backend-generated UUID), `mode`, `provider`, `service_name`, nullable timezone-aware `departure_at` and `arrival_at`, nullable positive `duration_minutes`, nullable `price`, nullable `booking_url`, and timezone-aware `retrieved_at`. A price has `{amount: number, currency: string, type: "live" | "estimate"}`. Amounts cover **all travelers and every requested leg, including a return when requested**. The adapter must supply a complete supported journey; the backend never stitches unrelated tickets or claims an unsupported multi-stop route exists.

`complete` means the requested modes have usable complete provider responses. `partial` indicates missing modes, provider failures, estimated/missing prices or missing links. `unavailable` means no valid offers. Confirmed live totals sort before estimates and unknown prices; within those groups amounts sort ascending. A live quote describes the provider response at `retrieved_at`, not a guarantee of current availability or final checkout charges.

Current production inventory response is intentionally unavailable while there are no licensed provider accounts/adapters:

```json
{
  "search_id":"generated-uuid",
  "status":"unavailable",
  "searched_at":"server-generated-timestamp",
  "currency":"INR",
  "results":[],
  "unavailable_modes":["car","train","flight","bus"],
  "warnings":["No verified transport offers are available for this request. No prices or booking links were invented."]
}
```

The IDs/timestamps above describe field roles, not real offers.

## Hotel search

Authenticated `POST /api/v1/travel/hotels/search` accepts:

```json
{
  "destination":"Jaipur, India",
  "check_in":"2026-12-10",
  "check_out":"2026-12-15",
  "travelers":2,
  "rooms":1,
  "star_ratings":[2,3,4,5],
  "currency":"INR"
}
```

Destination is 1-200 characters. Dates are exact YYYY-MM-DD, check-in is today (UTC) or later, and checkout is later by 1-30 nights. Travelers are 1-20; rooms are 1-20 and cannot exceed traveler count. Star filters are distinct integers 1-5; an empty list means no star filter. Unknown star ratings cannot satisfy an explicit star filter.

Top-level response: `search_id`, `status`, `searched_at`, `results`, `warnings`. Hotel results contain `id`, `hotel_name`, `location`, nullable `star_rating`, `provider`, nullable `nightly_price`, nullable `total_price`, nullable `booking_url`, and `retrieved_at`. Price objects use the same amount/currency/type fields. Nightly prices cover all requested rooms; total prices cover the complete stay and all rooms/travelers. The backend does not multiply a nightly rate and label the result a live total. Missing totals remain null. Statuses have the same complete/partial/unavailable meaning. There is no booking, ticket sale or payment endpoint: Virasat only redirects to a verified public provider page.

## Offer safety, ownership and provider setup

No transport/hotel vendor is currently integrated or registered. Search adapter tests use fixtures only; those fixtures never appear in the running application. The owner confirmed that no provider account is available yet. Both search routes are real, validated endpoints that return honest unavailable results in this deployment.

`search_providers.py` defines the `TransportProvider` and `HotelProvider` interfaces and empty registries. To enable inventory, select a licensed provider, obtain credentials and inventory permissions/commercial access, implement its official API adapter, run authenticated real searches, then register that tested adapter. There are **no provider-specific credential variables or enable flags implemented yet**; merely adding an arbitrary key cannot enable a capability. The adapter's `is_ready()` must authenticate/check inventory access, and `supports()` must enforce its countries, dates, stops, traveler and room limitations. Services requiring passenger ages or other unavailable request information must not assume values and fabricate a quote.

Booking URLs must be public HTTPS links returned by the provider, with no userinfo, fragments, control characters or credential query fields. Their host must match the adapter's verified booking-host allowlist. Raw upstream errors, credentials and private response bodies are not returned or logged. Invalid or stale offers are omitted and warnings indicate incomplete results.

Valid offers are saved in MongoDB `travel_offers` with their owner, original search request and expiry. They expire 15 minutes after the quote retrieval/search snapshot, whichever is earlier. A TTL index removes old records; selection queries enforce expiry immediately even if MongoDB cleanup is delayed. Another user's IDs, unknown IDs and expired IDs return the same 404. Mismatched route/dates/party/currency/room preferences return 409 and require a new search.

## Extended planning (backward compatible)

`POST /api/v1/travel/plans` still accepts the original minimal request and all old fields. New optional fields:

| Field | Type/default |
| --- | --- |
| origin | `{label: string}` or null |
| stops | ordered list of places, default `[]`, maximum 6 |
| departure_date | YYYY-MM-DD or null |
| return_date | YYYY-MM-DD or null; requires departure, cannot precede it |
| travel_mode | car/train/flight/bus or null |
| hotel_preferences | `{star_ratings: [], rooms: 1}` or null |
| selected_transport_id | UUID or null; requires origin and departure |
| selected_hotel_id | UUID or null; requires departure |

A request may include dates/preferences without selecting offers. For creation, departure cannot be in the past. Saved plans remain readable after their dates pass. `days` remains an independent 1-7 itinerary-card count, not automatically rewritten from the date interval. Route stops guide catalogue/web research and model context; this is not verified map routing or distance optimization. Countries and location identities are not inferred from unverified coordinates or labels.

When enough inputs exist, available provider results are included in model context. Without configured providers the itinerary can still use research and clearly labeled estimates. It does not create fake transport/hotel search offers. Intermediate destinations are researched as well. Selected offers must belong to the same user, be fresh, and match the requested journey/stay. Hotel stays must fit within the supplied travel dates (or departure plus itinerary days when no return is given).

The existing day cards and fields are retained. Added plan response fields are nullable `selected_offers` and `cost_summary`. `selected_offers` contains `transport`, `hotel`, `hotel_rooms`, `hotel_check_in`, and `hotel_check_out`. These are saved snapshots, so later GET/PDF calls do not query providers again. Old stored plans load with these fields null.

`cost_summary` contains `currency`, `itinerary_estimate`, `confirmed_total`, `selected_estimate_total`, `trip_total`, and `costs_complete`. Only provider prices explicitly marked live enter `confirmed_total`. Provider estimates enter `selected_estimate_total`; model day costs remain estimates. Selected transport covers the intercity journey separately from daily/local transport estimates. A selected hotel stay total replaces the model's accommodation estimate **only for the nights covered by that stay**, preventing double counting.

`estimated_total` remains the budget-comparison total; for selected offers it equals the itinerary estimate plus selected quote amounts, and can include decimal units. Legacy requests still produce integer whole-unit estimates. `budget_status` remains not_set/within_budget/over_budget. If selected prices or requested journey/hotel selections are missing, `costs_complete=false`: the frontend must present the budget as incomplete, not an all-in guaranteed price. Missing journey fares are not silently treated as verified zero costs. All quotes must be rechecked with the provider.

The PDF adds route, departure/return dates, transport/hotel preferences, selected provider snapshots, quote timestamps, separate confirmed/estimated cost summaries, and cautions when those fields exist. Legacy plans retain the existing layout and endpoints:

- `GET /api/v1/travel/plans/{plan_id}`
- `GET /api/v1/travel/plans/{plan_id}/pdf`

## Capability discovery and deployment readiness

Public `GET /api/v1/travel/capabilities` returns exactly four booleans: `transport_search`, `hotel_search`, `extended_planning`, and `profile_onboarding`.

The endpoint first checks MongoDB. Transport/hotel flags require at least one registered adapter to pass an authenticated readiness check; there are currently none, so both are false. `extended_planning` requires a successful small model-generation probe, not just an environment key. The AI probe is bounded to six seconds and cached for one minute per worker. A false result is conservative: a slow/loading/unreachable model is not advertised as operational. `profile_onboarding` is true when database-backed onboarding can operate. Readiness is a snapshot, not a guarantee that later providers will not time out.

Production target: [existing backend](https://virasatguide-backend-epsu.vercel.app). Frontend Origin: `https://virasat-frontend-nu.vercel.app`. Vercel deploys this repository using the existing pyproject FastAPI entrypoint. No frontend repository files are changed. The final release report records the verified deployed commit and observed production flags; `/capabilities` is authoritative for current readiness.

Required deployment settings include MongoDB, JWT, Google sign-in, frontend origin and `VULTR_INFERENCE_API_KEY`. Transport and hotel search still require separate inventory providers.

Public `GET /api/v1/travel/places/suggest?q=jaip` is now implemented locally. It returns an array of at most six objects with `id`, `label`, `name`, `country`, `country_code`, `latitude`, `longitude`, `provider`, and `source_url`. Short one-character queries and no matches return `[]`. Query length is 1-120; blank/markup input returns 422. Provider timeout is 504, unavailable provider is 503, invalid output is 502. Manual entry remains available. See the [exact autocomplete contract and licensing note](frontend-contract.md#location-suggestions). This update has not been deployed.

## Exact schemas and integration reference

[docs/openapi.json](openapi.json) is the exported complete OpenAPI contract, including every Pydantic request/response field, nullability, defaults, field constraints expressible in OpenAPI, authentication requirements and preserved endpoint. Cross-field and dynamic date rules described above are also enforced at runtime. The deployed `/openapi.json` and `/docs` expose the running release. Use this artifact to generate frontend types rather than guessing from illustrative offer examples.

New errors: profile/search input failures return 422; unknown/private/expired selected offers return 404; incompatible selected offers return 409. Provider search failures normally return 200 with an honest unavailable/partial search result. Database failures return 503. Existing model error statuses remain unchanged.


## Previous verified production release — 2026-11-22

This historical verification describes `ab16df5`, before the local Google-linked credential update below. It is not a claim that the new endpoints are deployed.

Feature release `ab16df5d3d7b4f2b73753c10b1a3945f7bbf7d46` was pushed to GitHub and successfully deployed to the existing `virasatguide-backend-epsu` Vercel project. Live health, MongoDB connectivity, the new OpenAPI paths, Google Continue's HTTPS callback and secure OAuth session cookie, authenticated profile update/read/persistence, unavailable transport/hotel contracts, input validation, cookie Origin protection, PUT CORS and logout were verified. The exact random production QA account and its resources were removed after verification. A browser's final Google consent/account-selection step still belongs to the user; automated signed-token tests cover the verified callback/account-creation logic.

Observed production capability response:

```json
{
  "transport_search": false,
  "hotel_search": false,
  "extended_planning": false,
  "profile_onboarding": true
}
```

Profile onboarding is operational. Transport and hotel inventory remain disabled because there is no licensed provider account or registered, live-tested adapter. Production AI did not pass the bounded generation probe; configure a valid Gemini key or a reachable hosted Ollama service before enabling those generation controls. Local Ollama successfully generated and saved legacy and dated itineraries, questions and stories during real-service checks; real Fish Audio MP3 generation and both PDF formats were also checked. Saved plans/PDF rendering do not need a new model call.

The release passed 196 automated tests and both package builds. Provider adapter tests use simulated fixtures and do not constitute real vendor integrations. Check the live capability endpoint again after any configuration change; the response above is a verification snapshot.


## Google-linked username/password setup (deployed 2026-11-22)

After Google Continue, read `/auth/me`. A Google-linked user with `credentials_set: false` can send:

```http
PUT /auth/credentials
Content-Type: application/json
```

```json
{"username":"Your.LoginName","password":"your-private-password"}
```

Use the existing Google HttpOnly cookie plus `credentials: "include"` and the frontend Origin, or a valid Bearer token. The response is the public profile shown above, with `login_username` set to the submitted display casing and `credentials_set: true`. `_id`, stable `username`, `google_sub`, personal onboarding and saved resource ownership remain unchanged. The route does not return a new token or a password/hash. The Google cookie remains valid. Future form-urlencoded `/auth/login` calls accept the chosen username case-insensitively and return a fresh `{access_token, token_type:"bearer"}` for the same stable account key. Google sign-in continues to use the verified Google subject.

Username: 3-32 ASCII letters, numbers, `.`, `_`, `-`; `google:` is reserved. Password: 8-128 characters, preserved exactly and hashed with Argon2 in a worker thread. New local registrations share these rules. Existing local accounts retain their identities, hashes and password-login support, including legacy names outside the new signup format. Unknown/wrong credentials both return the same 401. Setup returns 401 without authentication, 403 for a non-Google account/untrusted cookie Origin, 409 for configured credentials or a taken name, 422 for malformed inputs, and 503 for unavailable storage. Duplicate local registration retains its existing 400 response. Validation errors omit submitted input values.

Run the safe login-name audit/migration before starting this version against an existing database. Startup also reruns it idempotently and refuses ambiguous collisions. See [migration steps, test evidence and release status](frontend-contract.md). No existing account, saved story, session, plan, offer or index is deleted.

## Web-researched booking links

Signed-in users can call `POST /api/v1/travel/transport/booking-links` using the same body as `/transport/search`, or `POST /api/v1/travel/hotels/booking-links` using the same body as `/hotels/search`. The response contains only URLs:

```json
{"urls": ["https://example.com/booking"]}
```

The URL above illustrates the response shape. The backend searches each requested transport mode separately with service-specific terms, using DuckDuckGo and then Bing when the first engine fails or has no relevant results. A car-only request stays car-only. All-mode requests balance results across modes before adding extra providers, up to five URLs in total. Providers are deduplicated by domain.

Only search-returned HTTPS pages with matching service and city evidence are eligible. Explicit city aliases are accepted: for example, `Banglore`, `Bangalore` and `Bengaluru` identify the same city, as do `Mysore` and `Mysuru`. Queries use the canonical spelling; original request fields and response schemas are preserved. Hyphenated and underscored provider URLs are matched consistently. Mode classification uses the title/path/query, so a provider domain containing “cab” cannot make a flight page qualify as a car result. Article/blog paths, stale dated URLs, explicit reverse routes, search-engine advertising redirects, and unrelated pages are excluded. These are relevance filters, not proof of provider authorization or inventory. Searches can still be incomplete, and ambiguous city names or multi-stop routes may return no matching pages. No journey availability is implied by a link.

Successful public searches are cached in MongoDB for six hours per normalized route and mode, shared across Vercel workers. Only real, filtered search pages are stored; no prices, traveler records or credentials are cached. Expired entries are ignored and removed by a TTL index; cached URLs are revalidated before use. Empty searches and failures are never cached, and cache errors fall back to fresh search. Fresh-cache hits do not depend on DuckDuckGo/Bing being available. First-time or expired-cache searches can still return temporary errors.

Qwen optionally ranks the filtered pages. If it times out, is unavailable, returns invalid indexes, or selects nothing, deterministic selection uses the same filtered pages. Each mode's search has a 20-second deadline; optional AI ranking has an eight-second deadline. Successful modes survive another mode's failure. If no useful pages survive, return 503; if at least one mode hits the search deadline and none succeed, return 504. The response body remains exactly `{"urls": [...]}` and cannot describe individual missing modes; an all-mode response is best-effort coverage, not a completeness guarantee.

The frontend should label these **Check on provider**. Users may need to re-enter dates, route, travelers, and rooms. Search establishes neither current availability nor a fare, and these endpoints do not create selectable offers.

### Inventory readiness and unchanged capability contract

The existing four capability fields remain unchanged: `transport_search`, `hotel_search`, `extended_planning`, and `profile_onboarding`. No per-mode field has been added. The two inventory flags remain false without ready, authenticated inventory adapters. Other flags continue to reflect their existing database/model probes.

No authorized travel-inventory account or provider credentials have been supplied, so no real adapter has been registered. Car, train, flight, bus, and all hotel markets remain **booking links only**; no live quotes or fuel/toll estimates are supplied. Confirmed `/transport/search` and `/hotels/search` continue to return explicit `unavailable` responses without fictional prices or URLs. Their request/response schemas, ownership, offer expiry, and selected-offer validation remain intact.

To enable real inventory, the owner must provide the approved provider name, licensed modes/markets, API documentation, and account access; configure its credentials privately on the backend. No new provider environment variable is required for this booking-link update. An adapter must be implemented and tested against that provider's authenticated inventory before registration. Partial-mode inventory will require a separately agreed, backward-compatible coverage field before enabling the aggregate transport capability. The frontend needs no provider API keys.

See [booking-link verification](booking-links-verification.md) for tests and deployment results.
