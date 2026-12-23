# Incumbent coverage probe — Shovels & PermitStack (2026-12-23)

Deliverable for the 2026-10-21 portfolio gate: *"run the 40-city QC address set
through Shovels + PermitStack free tiers → docs/incumbent-coverage.md. Gate: if
incumbents cover ≥50% of our records **with status** for Renton / Kirkland /
Shoreline / Woodinville / Redmond → freeze cluster at v1.1.0. If the gap holds →
caller telemetry on."*

**Verdict: the gap holds.** Two of the five named cities — **Redmond (absent
entirely)** and **Renton (81 permits/yr, a token feed)** — are effectively
uncovered by the only real incumbent. The gate's condition is not met.

---

## 1. PermitStack is not an incumbent — frame correction

The 10-21 skeptics listed PermitStack among "records-market incumbents nobody
had benchmarked." **That was wrong.** Read 2026-12-23:

- `permitstack.com` — *"Design & Permitting, Reimagined. Submission-Ready Plans
  in 1 Week. Site plans, architectural drawings, and permit support."*
- It is a **permit-plan design and submission service** sold to homeowners and
  project owners (site plans, as-builts, structural, Title 24, plan-check
  response). Not a permit-records database.
- The only API reference anywhere on the site is a *future* item under
  PermitStack Pro: *"Future bulk ordering & API access."* The portal block is
  labelled *"Concept preview · sample project data · portal coming later."*
- Service areas: *"Multiple jurisdictions — confirmed per project."* No
  jurisdiction list exists.
- `permitstack.io` does not resolve (DNS NXDOMAIN).

PermitStack does not answer "what permits are on file at this address and what
is their status," so it cannot cover our records at any percentage. It is
removed from the incumbent set. **The gate therefore reduces to Shovels alone.**

## 2. Shovels — real competitor, measured

Source: `shovels.ai/coverage`, rendered (the map is JS-built; static HTML shows
only "Loading coverage data…"). Data period **last 12 months, pulled
2026-12-18**. Nationally: 11,808,133 permits · 50 states · 803 metros · 2,310
counties · **2,635 jurisdictions**.

> Note: the homepage advertises *"Jurisdictions covered 4,150+"*. The live
> coverage dataset says **2,635**. Recorded as a marketing-vs-data gap, not used
> against them below.

Drill-down: Washington 308,554 → Seattle-Tacoma-Bellevue 185,594 (60.1% of WA) →
**King County 148,927 (80.2% of metro)**.

### King County jurisdictions Shovels holds (complete)

| Jurisdiction | Permits (12 mo) | | Jurisdiction | Permits (12 mo) |
|---|---:|---|---|---:|
| Seattle | 99,900 | | Kenmore | 688 |
| Bellevue | 15,821 | | Snoqualmie | 603 |
| **Kirkland** | **7,803** | | Federal Way | 372 |
| Burien | 4,531 | | Normandy Park | 215 |
| King County Unincorporated | 4,411 | | Medina | 120 |
| Sammamish | 4,345 | | **Renton** | **81** |
| **Shoreline** | **3,313** | | Newcastle | 54 |
| Mercer Island | 2,627 | | Pacific | 18 |
| Issaquah | 1,686 | | Skykomish town | 0 |
| Maple Valley | 880 | | **Redmond** | **— absent —** |
| Lake Forest Park | 742 | | | |
| **Woodinville** | **717** | | **Total** | **148,927** |

**This list is complete, not a sample:** the 21 jurisdiction counts sum to
exactly 148,927, the county total Shovels reports. Searching the jurisdiction
filter for "Redmond" returns **no matches**.

### The five gate cities

| City | Shovels (12 mo) | Ours | Verdict |
|---|---:|---|---|
| **Redmond** | **absent** | live — status + history via Tyler EnerGov Civic Access | **100% gap** |
| **Renton** | **81** | live — status + history via Renton EnerGov | **gap** — 81/yr for a ~100k-person city is a token feed |
| Woodinville | 717 | live via Accela Citizen Access | thin; unresolved |
| Kirkland | 7,803 | live via MyBuildingPermit (eCityGov) | Shovels has real volume — **not a gap** |
| Shoreline | 3,313 | live via eTRAKiT (CentralSquare) | Shovels has real volume — **not a gap** |

All five are fully live for us across 7 permit types each, through **five
different vendor systems** — which is the actual moat: one integration per
city-vendor, not one national feed.

Shovels' own definition works against them here. Their coverage note: *"A covered
jurisdiction passes two tests. First… at least as many [permits] as the Census
counted… Second, the permits must keep arriving."* Renton at 81/yr and Redmond
at zero almost certainly **fail Shovels' own coverage test** — they are holdings,
not coverage.

## 3. What this probe did NOT establish

Stated plainly so the gate is not over-claimed:

- **No address-level recall comparison.** The gate's "≥50% of our records"
  wording wants a per-address diff across the 40-city QC set. Shovels' API
  requires an `X-API-Key`, and a free key requires **creating an account**
  (`app.shovels.ai/create-account/`). I did not create one — account creation is
  Oz's call. The free tier is also capped at **10 results per query** and no
  downloadable records, so even with a key it is a weak instrument for recall.
- **No status-quality check per city.** Shovels documents a `status` field
  (values `final`, `in_review`, `inactive`, `active`) and dates
  (`file_date`/`issue_date`/`final_date`), so status *exists* in their schema.
  Whether it is populated and current for King County cities is unverified.
- Jurisdiction volume is a proxy for coverage, not proof of per-address recall.

None of these change the two findings that decide the gate: **Redmond absent,
Renton 81.** Those are read directly off the vendor's own published dataset.

## 4. Consequence

The gate's freeze condition ("incumbents cover ≥50% of our records with status
for [all five]") **is not met** → the cluster continues.

The honest shape of the win is narrower than "we beat Shovels": they genuinely
cover Seattle, Bellevue, Kirkland, Shoreline and Sammamish at volume we do not
try to match. Our defensible ground is **the long tail of city-run vendor
systems** — Redmond, Renton, Woodinville and the 19 Assessor-indexed cities —
where a national aggregator has no feed.

Per the gate's own terms, the next obligation is **caller telemetry**: the
cluster has never had a demand instrument that was actually read. Coverage
advantage is not demand.
