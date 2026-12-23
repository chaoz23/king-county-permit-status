# Epic: Agent-legible epistemics — make what we know about our data queryable

**Status:** workstream A complete; B/C pending, D blocked on telemetry
**Size target:** 8–14 PRs
**Origin:** [shovels-comparison.md](shovels-comparison.md) lessons 1, 2, 3, 5.
Lesson 4 (`permit_timeline_stats`) is deliberately **not** in this epic — it is
the only growth-shaped item and is filed separately as a feature request.

**Thesis:** Everything we know about our own data quality — live vs indexed,
which vendor system, whether status exists, how fresh, how complete — lives in
README prose, a badge, or REST-only JSON. The only consumer that matters is an
agent, and an agent cannot read a README. It must spend a lookup to infer what
we already know. Meanwhile our central coverage claim ("🟢 20/39 cities live")
is self-reported with no independent denominator, which is the same epistemic
weakness we criticised in Shovels' homepage jurisdiction count.

This epic makes the epistemics **queryable** and the coverage claim
**falsifiable**.

**What this epic is not:** it improves *how we answer*, not *whether anyone
calls*. None of it creates demand. Sequencing below reflects that.

---

## Baseline (measured 2026-12-23)

| Surface | Today | Gap |
|---|---|---|
| MCP tools | **1** (`king_county_permit_status`: query, limit, since, types, contractor, license) | no way to ask "do you cover X?" without spending a lookup |
| Coverage claim | README badge "🟢 20/39 live · 🟠 19/39 indexed" | self-asserted; no external anchor; no recency test |
| Coverage data | `/vendor-map.json` (REST only), `scripts/gen_scorecard.py` | computed but not callable by an agent |
| Status | per-city raw strings + derived `is_open` + `open_basis_counts` | no named/documented enum to branch on |
| Freshness | response-level `fetched_at`, `trust_level` (live/fallback) | nothing per record; "absent" vs "not ingested" indistinguishable |
| Jurisdiction id | lowercased city-name string (+ `CITY_LIMITS_NAME_MAP` papering over "Beaux Arts") | unstable key for tool composition |
| Caller budget | 30/min per client, discovered by receiving a 429 | caller cannot self-throttle |

Comparator, for calibration: Shovels publishes a coverage test anyone can check
(hold ≥ the Census Building Permits Survey count for the trailing 12 months,
*and* receive ≥ one month's share in 4 of the last 6 complete months) and exposes
jurisdictions / cities / counties / meta / usage as queryable surfaces.

---

## Workstream A — Falsifiable coverage (lesson 1) · **do first, regardless**

Rationale: this is the one workstream that is not about demand. It stops us
making a claim we cannot defend, and it catches a city whose portal silently
dies — which today keeps its green dot indefinitely.

### ⚠️ A1/A2 corrected 2026-12-23 — the original design was not implementable

Two assumptions in the first draft of this epic were wrong, both caught before
writing code:

1. **"Anchor against the Assessor index we already ingest."** That index is
   **per-parcel only** (`Detail.aspx?ParcelNbr=`, `assessor_lookup(pin)`). There
   is no bulk per-city query, so a per-city 12-month count would mean iterating
   every parcel in the city — infeasible, and abusive to a county server.
2. **"Compute `months_with_arrivals`" (Shovels' recency test).** Every probe in
   `scripts/source_health.py` queries a **fixed known-good address**, so
   `newest_record_date` is the newest permit *at that address* — a static
   historical fact, identical for a healthy feed and a frozen one. The
   MyBuildingPermit probes return only a liveness bit, no rows at all. An
   arrival test needs a per-vendor "recent permits for this city" probe, which
   most of these portals do not expose by address search.

**What is actually measurable today**, and is what A1 now implements: sustained
answerability, and silent truncation. Both are real failure modes — the
`empty` outcome comment in `source_health.py` already notes "a drop to `empty`
is a real signal."

**Not claimed:** detecting a frozen feed. Tracked as a follow-on (needs new
recent-permit probes per vendor). The Census BPS remains available as a
secondary *floor* check — if we hold fewer permits than the Census counted new
buildings we are definitely missing data — but it is a floor, not a
completeness ratio, since BPS counts new construction and we return all types.

- **A1** ✅ — `scripts/coverage_anchor.py`: derive a **measured** tier per city
  from the trailing source-health history (window 6, needs 4 `ok`), flagging
  record-count collapse (<50% of window median) and newest-date regression.
  **Fail-safe:** below 4 sweeps the verdict is `INSUFFICIENT_HISTORY` and
  nothing is demoted — thin data never demotes a city, the same discipline as
  the QA decision-readiness gate. `source_health.py` now captures
  `newest_record_date` and appends each sweep to `source_health_history.jsonl`.
  Note the sweep is **weekly**, so the gate cannot judge for ~4 weeks.
- **A2** ✅ — The test, its thresholds and its *limits* are emitted into
  `docs/vendor-map.md` by `gen_vendor_map.py` (§ "How a coverage tier is
  earned"). Generated, not hand-written, and the numbers are read from
  `coverage_anchor` itself so the doc cannot drift from the test.
- **A3** ✅ — `gen_scorecard.py` consults the measured tier and renders
  **🔴 Demoted** for any city declaring `live` that history does not support,
  with a legend entry pointing at the test. Fail-safe: `INSUFFICIENT_HISTORY`
  and `NO_PROBE` leave the badge untouched, and a broken anchor cannot
  silently rewrite coverage claims. Verified byte-identical today apart from
  the new legend line.
- **A4** ✅ — `coverage_anchor.py --check` runs in the weekly source-health
  workflow; `--strict` now also fails on a demotion. This is
  `extraction-completeness-oracle` applied to ourselves.
- **A5** ✅ — The sweep carries its own verdict: `source_health.py` adds a
  `coverage` block to `source_health.json` and prints
  `⚠️ TIER DEMOTION …` when a declared tier is no longer supported, so the
  demotion is in the committed artifact rather than left for a reader to
  infer from a red probe.

**Exit:** ✅ reached — the badge is a measurement with a published method, and
no city can hold a tier it does not earn. Caveat carried forward: the arrival
(frozen-feed) test remains unimplemented and is not claimed.

## Workstream B — Coverage as MCP tools (lesson 2) · **cheapest real win**

The data already exists (`/vendor-map.json`, `gen_scorecard.py`); only the
surface is missing.

- **B1** — MCP tool `jurisdictions()` → the 39 cities + unincorporated, with
  stable ids (depends on D3).
- **B2** — MCP tool `coverage(city?)` → `{tier, system, has_status,
  anchor_ratio, months_with_arrivals, last_verified}` (depends on A1).
- **B3** — Mirror both over REST for parity and add them to `tool.json`,
  `openapi.json`, and `llms.txt`.
- **B4** — README "For agents" section: lead with "ask `coverage()` before you
  ask for an address."

**Exit:** an agent can decide whether to call us *before* spending a lookup.

## Workstream C — Status vocabulary (lesson 3)

- **C1** — Define `status_normalized` as a documented enum over the existing
  `is_open` / `open_basis_counts` machinery. Keep the raw per-city string
  alongside it — raw is what a human cites, the enum is what an agent branches on.
- **C2** — Publish the enum and the per-vendor mapping in `tool.json` and the
  MCP tool description, so the vocabulary is discoverable rather than learned.
- **C3** — Golden tests pinning the mapping per vendor system, so a portal
  wording change is a test failure and not a silent reclassification.

**Exit:** an agent branches on 4–5 documented values instead of six vendors'
dialects.

## Workstream D — Record-level epistemics & ergonomics (lesson 5) · **gate on telemetry**

Do **not** start D until `/usage` shows a non-owner caller. These are
affordances for clients we do not yet know we have.

- **D1** — Per-record `first_seen` (when *we* ingested it), distinct from
  `applied/issued/finaled`. For a tool whose answer is often a negative, this is
  what separates "no such permit" from "not ingested yet."
- **D2** — Caller-facing budget: a cheap `remaining`/`reset_at` view (the
  limiter already tracks per-key windows) so an autonomous client can
  self-throttle instead of discovering the limit via 429.
- **D3** — Stable jurisdiction ids (`king:renton` style, matching the parcel
  namespacing Kolmo uses) with the name-string map kept as an alias layer.

**Exit:** a client can reason about staleness and budget without guessing.

---

## Sequencing & gates

1. **A** — unconditional. It is about not asserting what we cannot defend.
2. **B** — unconditional and cheap; it is the item most likely to matter if a
   caller ever arrives, and it costs little if none does.
3. **C** — after A/B.
4. **D** — **blocked** until caller telemetry records an external caller.

**Honest framing (per `gate-minus-one`):** if telemetry shows zero non-owner
callers after a fair window, A and B still earned their keep (we stop making an
unanchored claim, and dead feeds get caught), but C and D should not be built
for an audience that does not exist. That is the kill-test for this epic: *would
we start workstream D today?* Today the answer is no.
