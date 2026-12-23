# Shovels — what we can learn for an MCP product (2026-12-23)

Companion to [incumbent-coverage.md](incumbent-coverage.md), which answered
*"do they cover our cities"* (no: Redmond absent, Renton 81/yr). This answers the
more useful question: **what are they doing better that an agent-facing product
should copy?**

Sources: `shovels.ai/coverage` (rendered), `docs.shovels.ai` API reference,
`shovels.ai/pricing`. Nothing here is copied code — these are design
observations from published schemas, docs and live numbers.

---

## 0. The uncomfortable one first

Shovels publishes a **falsifiable coverage contract with an external anchor**:

> "A covered jurisdiction passes two tests. First, Shovels must hold enough
> permits: we compare its last 12 months of permits with the new buildings the
> Census counted in the same period, and Shovels must hold at least as many.
> Second, the permits must keep arriving: in at least 4 of the last 6 complete
> months, Shovels must receive one month's share of that Census count."

A third party can check that. Ours is a README badge — **"🟢 20/39 cities live"** —
self-reported, with no independent denominator and no recency test.

This is *our own stated principle*. `extraction-completeness-oracle`: *"honest
refusal hides incompleteness; cross-check registry size vs an independent anchor
in CI."* Shovels practices the thing we preach. We also criticised their
homepage ("4,150+ jurisdictions") for overstating the live dataset (2,635) — our
own 20/39 badge is the same genre of unanchored claim. Fix ours before reusing
that criticism.

**Actionable:** anchor per-city coverage against an independent denominator and
fail cities that miss it. Two anchors are already available to us — the Census
Building Permits Survey (their anchor) and the **King County Assessor parcel
index, which we already ingest**. A city whose live portal silently dies would
currently keep its 🟢; an anchored test would catch it.

## 1. The MCP-specific gap: coverage is readable, not queryable

Our entire MCP surface is **one tool**:

| | Shovels (REST) | Ours (MCP) |
|---|---|---|
| Tools/surfaces | permits, contractors, decisions, properties, addresses, cities, counties, jurisdictions, states, lists, meta, usage | `king_county_permit_status` (query, limit, since, types, contractor, license) |
| "Do you cover X?" | `GET /v2/jurisdictions/search?q=` | **not answerable** — README prose + `/vendor-map.json` (REST only) |
| Coverage as data | per-jurisdiction volumes, drillable | scorecard table in README |

An agent cannot read a README. Everything we know about our own quality —
live vs indexed, which vendor system, whether status exists, how fresh — is
invisible to the only consumer that matters. The agent must spend a lookup and
infer.

**Actionable (highest value, small):** promote what we already compute into MCP
tools. We *have* `/vendor-map.json` and a scorecard generator; they just aren't
callable:
- `coverage(city?)` → `{tier: live|indexed|blocked, system, has_status, anchor_ratio, last_verified}`
- `jurisdictions()` → the 39 + unincorporated, with stable ids

This is the cheapest real improvement on the list: the data exists, the surface
doesn't.

## 2. Normalised status enum *and* the raw string

Shovels collapses thousands of jurisdictions to four values — `final`,
`in_review`, `inactive`, `active` — and documents them as filterable.

We pass through per-city vocabulary ("Issued", "View Details", …) plus a derived
`is_open` with an `open_basis_counts` breakdown. We are most of the way there;
what is missing is a *named, documented enum* an agent can branch on without
learning six vendors' dialects. Keep the raw string for humans and citation.

## 3. Freshness per record, not per response

Shovels carries `first_seen_date` on the permit — when *they* ingested it,
distinct from `file_date` / `issue_date` / `final_date`.

We return response-level `fetched_at` and `trust_level` (live/fallback), which
is good, but per-record ingestion time is what lets an agent distinguish **"no
such permit"** from **"we have not ingested it yet."** For a tool whose answer is
often a negative, that distinction is the whole ballgame.

## 4. Sell answers, not just records

Shovels derives `approval_duration`, `construction_duration`, `total_duration`,
`inspection_pass_rate`.

We return permits and leave the model to compute. But the question people
actually ask is *"how long will a kitchen remodel permit take in Renton?"* —
which is a statistic over records we already hold (the Assessor index has issue
dates back to the late 1990s). A `permit_timeline_stats(city, type)` tool turns
our archive into an answer rather than a result set, and it is the kind of
question an LLM is asked but cannot answer from a single address lookup.

## 5. Tell the caller its own budget

`GET /v2/usage` **costs no credits** — a caller can check its own consumption and
self-throttle.

We rate-limit at 30/min per client and the agent discovers this by receiving a
429. Our new `/usage` endpoint is owner-gated telemetry *for us*. A caller-facing
"your remaining budget" view is a genuine affordance for an autonomous client,
and it is nearly free given the limiter already tracks per-key windows.

## 6. Stable jurisdiction identifiers

Shovels keys jurisdictions by `geo_id`. We key by lowercased city-name string.
Kolmo namespaced parcels (`king:7222000353`). Name strings break on
"Beaux Arts" / "Beaux Arts Village" — we already carry a `CITY_LIMITS_NAME_MAP`
to paper over exactly that. Stable ids matter more once tools compose.

---

## What NOT to copy

- **National breadth.** The coverage probe proved the opposite: they own Seattle
  and Bellevue at volume we should not chase; our ground is the long tail of
  city-run vendor systems where they have no feed.
- **Per-record credit metering.** Not our model; it also makes their free tier a
  weak instrument (10 results/query), which is why our recall diff is unverified.
- **Headline numbers ahead of the dataset.** See §0 — including our own badge.

## Ranked for us

1. **Anchored, falsifiable coverage test** (§0) — fixes a claim we currently
   cannot defend, and catches silently-dead city feeds.
2. **Coverage/jurisdictions as MCP tools** (§1) — data exists, surface does not.
3. **Documented status enum alongside raw** (§2).
4. **`permit_timeline_stats`** (§4) — the only item here that adds a *reason to
   call us* rather than improving how we answer.
5. Per-record `first_seen` (§3), caller budget (§5), stable ids (§6).
