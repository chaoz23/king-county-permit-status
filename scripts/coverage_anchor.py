#!/usr/bin/env python3
"""Measure each city's coverage tier instead of taking the declared one.

EPIC-3 workstream A. The README badge ("20/39 live") is asserted by
routing_data/adapter config; nothing checks it. A city whose portal quietly
stops answering, or starts truncating history, keeps its tier forever. This
derives a *measured* tier from the trailing source-health history and reports
any city whose declared tier exceeds it.

WHAT THIS MEASURES (honest scope)
  - sustained answerability: outcome `ok` across a trailing window of sweeps
  - silent truncation: record count or newest-record date at the fixed probe
    address regressing versus that window

WHAT IT DOES NOT MEASURE, AND WHY
  Shovels' second test is "permits keep arriving" (one month's Census share in
  4 of the last 6 months). We cannot compute that: every probe in
  scripts/source_health.py queries a FIXED known-good address, so
  `newest_record_date` is the newest permit at that address -- a static
  historical fact, identical for a healthy feed and a frozen one. The MBP
  probes return only a liveness bit, no rows at all. A real arrival test needs
  a per-vendor "recent permits for this city" probe, which most of these
  portals do not expose by address search. Tracked as a follow-on; until then
  this tool must not claim to detect a frozen feed.

  It also does not use the Assessor index as a per-city denominator: that index
  is per-parcel only (Detail.aspx?ParcelNbr=), so a per-city count would mean
  iterating every parcel in the city.

FAIL-SAFE: with fewer than MIN_SWEEPS of history the measured tier is
INSUFFICIENT_HISTORY and nothing is demoted. Thin data never demotes a city --
the same discipline as the QA decision-readiness gate.

    python3 scripts/coverage_anchor.py            # report
    python3 scripts/coverage_anchor.py --json     # machine-readable
    python3 scripts/coverage_anchor.py --check    # exit 1 if declared > measured
"""
import json
import os
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import lookup  # noqa: E402

HISTORY_PATH = os.path.join(ROOT, "source_health_history.jsonl")
HEALTH_PATH = os.path.join(ROOT, "source_health.json")

WINDOW = 6          # trailing sweeps considered
MIN_OK = 4          # of WINDOW must be `ok` to hold a live tier (Shovels' shape)
MIN_SWEEPS = 4      # below this, refuse to judge
TRUNCATION_FLOOR = 0.5   # current records < 50% of window median = truncation

# city -> probe key(s) backing it. Mirrors scripts/gen_scorecard.py HEALTH_KEYS.
HEALTH_KEYS = {"renton": ["renton"], "seattle": ["seattle"], "bellevue": ["bellevue"],
               "shoreline": ["shoreline"], "redmond": ["redmond"],
               "woodinville": ["accela:WOODINVILLE"],
               "king county": ["accela:kingco"],
               "normandy park": ["smartgov:normandy park"],
               "carnation": ["smartgov:carnation"],
               "seatac": ["lama:seatac"]}


def load_history() -> list[dict]:
    rows = []
    try:
        with open(HISTORY_PATH) as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
    except OSError:
        pass
    if not rows:            # bootstrap from the current snapshot, if any
        try:
            with open(HEALTH_PATH) as f:
                snap = json.load(f)
            rows = [{"checked_at": snap.get("checked_at"),
                     "sources": {k: {"outcome": v.get("outcome"),
                                     "records": v.get("records"),
                                     "newest_record_date": v.get("newest_record_date")}
                                 for k, v in (snap.get("sources") or {}).items()}}]
        except (OSError, ValueError):
            rows = []
    return rows


def probe_keys_for(city: str) -> list[str]:
    if city in HEALTH_KEYS:
        return HEALTH_KEYS[city]
    name = city.lower()
    if any(n.lower() == name for n in lookup.JURISDICTIONS.values()):
        return [f"mbp:{name}"]
    return []


def measure(city: str, history: list[dict]) -> dict:
    keys = probe_keys_for(city)
    if not keys:
        return {"measured": "NO_PROBE", "reason": "no source-health probe backs this city"}
    window = history[-WINDOW:]
    if len(window) < MIN_SWEEPS:
        return {"measured": "INSUFFICIENT_HISTORY", "sweeps": len(window),
                "reason": f"{len(window)} sweeps < {MIN_SWEEPS} required to judge"}

    per_key = {}
    for k in keys:
        obs = [(w.get("sources") or {}).get(k) for w in window]
        obs = [o for o in obs if o]
        if not obs:
            per_key[k] = {"ok": 0, "n": 0, "note": "absent from history"}
            continue
        oks = sum(1 for o in obs if o.get("outcome") == "ok")
        counts = [o.get("records") for o in obs if isinstance(o.get("records"), int)]
        median = statistics.median(counts) if counts else None
        current = counts[-1] if counts else None
        truncated = (median not in (None, 0) and current is not None
                     and current < TRUNCATION_FLOOR * median)
        dates = [o.get("newest_record_date") for o in obs if o.get("newest_record_date")]
        regressed = bool(dates) and dates[-1] < max(dates)
        per_key[k] = {"ok": oks, "n": len(obs), "median_records": median,
                      "current_records": current, "truncated": truncated,
                      "newest_regressed": regressed}

    judged = [v for v in per_key.values() if v.get("n")]
    if not judged:
        return {"measured": "INSUFFICIENT_HISTORY", "per_key": per_key,
                "reason": "probe(s) absent from the trailing window"}
    sustained = all(v["ok"] >= min(MIN_OK, v["n"]) for v in judged)
    clean = not any(v.get("truncated") or v.get("newest_regressed") for v in judged)
    reasons = []
    for k, v in per_key.items():
        if v.get("n") and v["ok"] < min(MIN_OK, v["n"]):
            reasons.append(f"{k}: ok {v['ok']}/{v['n']} < {min(MIN_OK, v['n'])}")
        if v.get("truncated"):
            reasons.append(f"{k}: records {v['current_records']} vs median {v['median_records']}")
        if v.get("newest_regressed"):
            reasons.append(f"{k}: newest record date regressed")
    return {"measured": "live" if (sustained and clean) else "degraded",
            "per_key": per_key, "reason": "; ".join(reasons) or "sustained + no regression"}


def declared_tier(city: str) -> str:
    try:
        return "live" if lookup.permit_type_routing(city)["building"]["live"] else "indexed"
    except Exception:
        return "unknown"


def main() -> int:
    history = load_history()
    cities = sorted(set(list(lookup.JURIS_BY_NAME) + list(HEALTH_KEYS)))
    rows, violations = [], []
    for city in cities:
        dec = declared_tier(city)
        m = measure(city, history)
        row = {"city": city, "declared": dec, **m}
        rows.append(row)
        if dec == "live" and m["measured"] == "degraded":
            violations.append(row)

    if "--json" in sys.argv:
        print(json.dumps({"sweeps_available": len(history), "window": WINDOW,
                          "min_ok": MIN_OK, "min_sweeps": MIN_SWEEPS,
                          "cities": rows, "violations": violations}, indent=1))
    else:
        print(f"Coverage anchor — {len(history)} sweep(s) of history "
              f"(window {WINDOW}, need {MIN_OK} ok, min {MIN_SWEEPS} to judge)\n")
        for r in rows:
            if r["measured"] == "NO_PROBE":
                continue
            flag = "  <-- DECLARED > MEASURED" if r in violations else ""
            print(f"  {r['city']:22} declared={r['declared']:8} measured={r['measured']:22}"
                  f" {r.get('reason','')[:60]}{flag}")
        n_nop = sum(1 for r in rows if r["measured"] == "NO_PROBE")
        print(f"\n  {n_nop} cities have no backing probe (cannot be measured at all)")
        print(f"  {len(violations)} city/cities declare a tier above what history supports")

    if "--check" in sys.argv:
        return 1 if violations else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
