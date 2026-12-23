"""EPIC-3 A1: the measured-tier test must actually detect what it claims."""
import json
import os
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import coverage_anchor as ca  # noqa: E402


def sweeps(n, *, key="renton", outcome="ok", records=24, newest="2026-12-01"):
    return [{"checked_at": f"2026-12-{i+1:02d}T00:00:00+00:00",
             "sources": {key: {"outcome": outcome, "records": records,
                               "newest_record_date": newest}}}
            for i in range(n)]


class MeasureTests(unittest.TestCase):
    def test_refuses_to_judge_on_thin_history(self):
        """Thin data must never demote a city."""
        for n in range(0, ca.MIN_SWEEPS):
            m = ca.measure("renton", sweeps(n))
            self.assertEqual(m["measured"], "INSUFFICIENT_HISTORY", f"n={n}")

    def test_sustained_ok_measures_live(self):
        m = ca.measure("renton", sweeps(6))
        self.assertEqual(m["measured"], "live")

    def test_stops_answering_measures_degraded(self):
        h = sweeps(6)
        for w in h[-3:]:                      # 3 of 6 blocked -> ok 3/6 < 4
            w["sources"]["renton"]["outcome"] = "blocked"
        m = ca.measure("renton", h)
        self.assertEqual(m["measured"], "degraded")
        self.assertIn("ok 3/6", m["reason"])

    def test_silent_truncation_measures_degraded(self):
        """Answering 'ok' while rows vanish is the quiet failure."""
        h = sweeps(6)
        h[-1]["sources"]["renton"]["records"] = 2      # vs median 24
        m = ca.measure("renton", h)
        self.assertEqual(m["measured"], "degraded")
        self.assertIn("records 2", m["reason"])

    def test_newest_date_regression_measures_degraded(self):
        h = sweeps(6)
        h[-1]["sources"]["renton"]["newest_record_date"] = "2024-01-01"
        m = ca.measure("renton", h)
        self.assertEqual(m["measured"], "degraded")
        self.assertIn("regressed", m["reason"])

    def test_city_without_a_probe_is_not_judged(self):
        m = ca.measure("hunts point", sweeps(6))
        self.assertEqual(m["measured"], "NO_PROBE")

    def test_declared_tier_reads_routing(self):
        self.assertIn(ca.declared_tier("renton"), ("live", "indexed"))


if __name__ == "__main__":
    unittest.main()


class ScorecardDemotionTests(unittest.TestCase):
    """EPIC-3 A3: a city must lose its badge when history stops supporting it."""

    def setUp(self):
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import gen_scorecard
        self.gs = gen_scorecard
        self._orig = gen_scorecard.measured_tier

    def tearDown(self):
        self.gs.measured_tier = self._orig

    def _status_for(self, city, verdict):
        self.gs.measured_tier = lambda c, _v=verdict: _v
        health = self.gs.load_health()
        _d, _kc, mbp, own_elec = self.gs.load()
        return self.gs.classify(city, mbp, own_elec, health)["status"]

    def test_degraded_demotes_a_live_city(self):
        self.assertEqual(self._status_for("renton", "degraded"), "🔴 Demoted")

    def test_live_keeps_its_badge(self):
        self.assertEqual(self._status_for("renton", "live"), "🟢 Live")

    def test_thin_history_never_demotes(self):
        """The fail-safe: unknown verdicts leave the badge untouched."""
        for verdict in ("INSUFFICIENT_HISTORY", "NO_PROBE"):
            self.assertEqual(self._status_for("renton", verdict), "🟢 Live", verdict)


class CoverageVerdictTests(unittest.TestCase):
    """EPIC-3 A5: the sweep itself must report a demotion, not just a red probe."""

    def test_verdict_shape(self):
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import source_health as sh
        v = sh.coverage_verdict()
        self.assertNotIn("error", v)
        self.assertIn("demoted", v)
        self.assertIn("cities", v)
        self.assertIsInstance(v["demoted"], list)
        for city, info in v["cities"].items():
            self.assertIn(info["declared"], ("live", "indexed", "unknown"))
            self.assertIn(info["measured"],
                          ("live", "degraded", "INSUFFICIENT_HISTORY"))

    def test_verdict_never_raises_on_missing_history(self):
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import coverage_anchor as ca
        import source_health as sh
        orig, ca.load_history = ca.load_history, lambda: []
        try:
            v = sh.coverage_verdict()          # must not raise
            self.assertEqual(v.get("demoted"), [])
        finally:
            ca.load_history = orig
