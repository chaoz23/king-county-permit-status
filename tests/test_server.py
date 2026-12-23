import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import sys
REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
import server  # noqa: E402


FAKE = {
    "action": "found", "permit_count": 1, "searched": ["Renton (EnerGov)"],
    "permits": [{"permit_number": "B25000947", "type": "Building", "status": "Issued",
                 "description": "", "address": "1817 Morris Ave S", "jurisdiction": "Renton",
                 "applied_date": "2025-01-01", "issued_date": None, "finaled_date": None,
                 "expires_date": None, "portal": None, "record_url": None, "is_open": True}],
    "input": "1817 Morris Ave S, Renton WA", "message": "Found 1 permit(s).",
    "trust_level": "live", "fetched_at": "2026-10-09T00:00:00+00:00",
    "parcel_id": "king:7222000353", "cite_as": "King County Permit Status",
    "jurisdiction": {"city": "Renton", "basis": "city-limits", "county": "king", "unincorporated": False},
}


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.calls = []

        def fake_lookup(q):
            cls.calls.append(q)
            return dict(FAKE, input=q) if q.strip() else {"action": "reject", "message": "blank"}

        cls._patch = patch.object(server, "run_lookup", side_effect=fake_lookup)
        cls._patch.start()
        # urlopen caches the first opener it builds for the whole process; other
        # test modules patch build_opener, so make sure we talk to a real one.
        urllib.request.install_opener(urllib.request.build_opener())
        server.CACHE = server.TTLCache(300)
        server.LIMITER = server.RateLimiter(per_key=5, global_limit=100)
        cls.httpd = server.serve("127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls._patch.stop()

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=5) as r:
            return r.status, r.headers, r.read()

    def rpc(self, body):
        req = urllib.request.Request(
            self.base + "/mcp", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
        with urllib.request.urlopen(req, timeout=5) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)

    def test_initialize_over_http_counts_the_client_once(self):
        """End to end: the handler must actually pass the labels to the
        recorder (by_action shipped unwired once), and a session is counted at
        initialize only, not again on its later calls."""
        import shutil
        import tempfile
        import time
        d = tempfile.mkdtemp(prefix="kcps-usage-")
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        with patch.object(server, "USAGE", server.UsageRecorder(d)):
            self.rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                      "params": {"protocolVersion": "2025-06-18",
                                 "clientInfo": {"name": "claude-ai", "version": "0.1"}}})
            self.rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            day = {}
            for _ in range(50):            # recording happens after the reply is sent
                days = server.USAGE.report()["days"]
                day = days[-1] if days else {}
                if day.get("requests", 0) >= 2:
                    break
                time.sleep(0.02)
        self.assertEqual(day["mcp_clients"], {"claude": 1})
        self.assertEqual(day["by_action"], {"mcp:initialize": 1, "mcp:tools/list": 1})

    def test_healthz_and_docs(self):
        status, _, body = self.get("/healthz")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        status, _, body = self.get("/openapi.json")
        spec = json.loads(body)
        self.assertEqual(spec["openapi"], "3.1.0")
        self.assertIn("Permit", spec["components"]["schemas"])
        self.assertIn("LookupResult", spec["components"]["schemas"])
        self.assertIn("is_open", spec["components"]["schemas"]["Permit"]["properties"])
        status, headers, body = self.get("/llms.txt")
        self.assertTrue(headers["Content-Type"].startswith("text/plain"))
        self.assertIn("/mcp", body.decode())
        status, _, body = self.get("/tool.json")
        self.assertEqual(json.loads(body)["name"], "king_county_permit_status")

    def test_rest_lookup_and_cache(self):
        n = len(self.calls)
        status, _, body = self.get("/api/lookup?q=1817+Morris+Ave+S,+Renton+WA")
        self.assertEqual(status, 200)
        d = json.loads(body)
        self.assertEqual(d["permit_count"], 1)
        self.assertFalse(d["cached"])
        status, _, body = self.get("/api/lookup?q=1817+morris+ave+s,+renton+wa")   # same, normalized
        self.assertTrue(json.loads(body)["cached"])
        self.assertEqual(len(self.calls), n + 1)

    def test_rest_requires_q(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/api/lookup")
        self.assertEqual(cm.exception.code, 400)

    def test_mcp_handshake_list_call(self):
        status, r = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                              "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                         "clientInfo": {"name": "t", "version": "0"}}})
        self.assertEqual(r["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("tools", r["result"]["capabilities"])
        status, r = self.rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(status, 202)
        status, r = self.rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool = r["result"]["tools"][0]
        self.assertEqual(tool["name"], "king_county_permit_status")
        self.assertTrue(tool["annotations"]["readOnlyHint"])
        self.assertIn("query", tool["inputSchema"]["properties"])
        status, r = self.rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                              "params": {"name": "king_county_permit_status",
                                         "arguments": {"query": "7222000353"}}})
        self.assertFalse(r["result"]["isError"])
        self.assertEqual(r["result"]["structuredContent"]["permit_count"], 1)
        self.assertEqual(json.loads(r["result"]["content"][0]["text"])["parcel_id"], "king:7222000353")

    def test_mcp_errors(self):
        _, r = self.rpc({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                         "params": {"name": "nope", "arguments": {}}})
        self.assertEqual(r["error"]["code"], -32602)
        _, r = self.rpc({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                         "params": {"name": "king_county_permit_status", "arguments": {}}})
        self.assertTrue(r["result"]["isError"])
        _, r = self.rpc({"jsonrpc": "2.0", "id": 6, "method": "resources/list"})
        self.assertEqual(r["error"]["code"], -32601)
        req = urllib.request.Request(self.base + "/mcp", data=b"{not json",
                                     headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 400)
        self.assertEqual(json.loads(cm.exception.read())["error"]["code"], -32700)

    def test_mcp_get_is_405(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/mcp")
        self.assertEqual(cm.exception.code, 405)

    def test_rate_limit(self):
        server.LIMITER = server.RateLimiter(per_key=2, global_limit=100)
        try:
            self.get("/api/lookup?q=a1+x+st")
            self.get("/api/lookup?q=a2+x+st")
            with self.assertRaises(urllib.error.HTTPError) as cm:
                self.get("/api/lookup?q=a3+x+st")
            self.assertEqual(cm.exception.code, 429)
            self.assertEqual(cm.exception.headers["Retry-After"], "60")
            # docs are never rate limited
            self.assertEqual(self.get("/healthz")[0], 200)
        finally:
            server.LIMITER = server.RateLimiter(per_key=5, global_limit=100)

    def test_cors_preflight(self):
        req = urllib.request.Request(self.base + "/mcp", method="OPTIONS")
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 204)
            self.assertEqual(r.headers["Access-Control-Allow-Origin"], "*")


class DocumentTests(unittest.TestCase):
    def test_openapi_result_schema_mirrors_tool_schema(self):
        spec = server.openapi()
        props = spec["components"]["schemas"]["LookupResult"]["properties"]
        for k in ("action", "trust_level", "next_step", "jurisdiction", "cite_as", "cached"):
            self.assertIn(k, props)

    def test_server_json_points_at_mcp(self):
        d = json.loads((REPO_ROOT / "server.json").read_text())
        self.assertEqual(d["remotes"][0]["type"], "streamable-http")
        self.assertTrue(d["remotes"][0]["url"].endswith("/mcp"))


if __name__ == "__main__":
    unittest.main()


class ShapingParamTests(unittest.TestCase):
    def test_parse_shaping_from_rest_and_mcp(self):
        self.assertEqual(server.parse_shaping({}), (50, None, None))
        self.assertEqual(server.parse_shaping({"limit": "5", "since": "2020-01-01", "types": "elec, mech"}),
                         (5, "2020-01-01", ["elec", "mech"]))
        self.assertEqual(server.parse_shaping({"limit": "all"}), (None, None, None))
        self.assertEqual(server.parse_shaping({"limit": "x", "types": ["Electrical"]}), (50, None, ["Electrical"]))
        self.assertEqual(server.parse_shaping({"limit": -3}), (0, None, None))

    def test_cached_full_result_shaped_per_request(self):
        many = [{"permit_number": f"P{i}", "type": "Electrical", "status": "Issued", "is_open": True,
                 "applied_date": f"20{i:02d}-01-01", "jurisdiction": "Renton"} for i in range(10, 70)]
        calls = []
        def fake(q):
            calls.append(q); return {"action": "found", "permits": many, "message": "m", "permit_count": 60}
        server.CACHE = server.TTLCache(300)
        with patch.object(server, "run_lookup", side_effect=fake):
            a = server.cached_lookup("addr", 5, None, None)
            b = server.cached_lookup("addr", None, "2050-01-01", None)
        self.assertEqual(len(calls), 1)                     # one fetch, two shapes
        self.assertEqual((len(a["permits"]), a["summary"]["total"], a["cached"]), (5, 60, False))
        self.assertTrue(b["cached"])
        self.assertTrue(all(p["applied_date"] >= "2050-01-01" for p in b["permits"]))
        self.assertEqual(b["summary"]["matched"], len(b["permits"]))


class CacheHoldsFullSetTests(unittest.TestCase):
    def test_server_caches_the_unshaped_lookup(self):
        """Caching lookup() (default limit 50) would make summary.total 50 forever."""
        import importlib
        fresh = importlib.reload(server)
        self.assertIs(fresh.run_lookup, server_lookup_all())


def server_lookup_all():
    import lookup
    return lookup.lookup_all


class ContractorParamTests(unittest.TestCase):
    def test_contractor_cached_and_shaped(self):
        calls = []
        def fake(name, lic, limit=None):
            calls.append((name, lic))
            return {"action": "found", "permits": [{"permit_number": "A", "applied_date": "2024-01-01", "is_open": True}],
                    "message": "m", "permit_count": 1, "coverage_note": "MBP only"}
        server.CACHE = server.TTLCache(300)
        with patch.object(server, "run_contractor", side_effect=fake):
            a = server.cached_contractor("Brambila", "", 50, None, None)
            b = server.cached_contractor("brambila", None, 1, None, None)
        self.assertEqual(len(calls), 1)
        self.assertFalse(a["cached"]); self.assertTrue(b["cached"])
        self.assertEqual(b["summary"]["total"], 1)

    def test_rpc_routes_contractor_argument(self):
        with patch.object(server, "cached_contractor", return_value={"action": "none", "permits": [], "summary": {}}) as cc, \
             patch.object(server, "cached_lookup") as cl:
            r = server.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": server.TOOL_NAME, "arguments": {"contractor": "Brambila", "limit": 5}}})
        cc.assert_called_once_with("Brambila", None, 5, None, None)
        cl.assert_not_called()
        self.assertFalse(r["result"]["isError"])
        r = server.handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                               "params": {"name": server.TOOL_NAME, "arguments": {}}})
        self.assertTrue(r["result"]["isError"])


class UsageRecorderTests(unittest.TestCase):
    """Caller telemetry: the demand instrument for this cluster.

    The gate it answers is 'is any non-owner calling this API at all', so the
    owner/external split and the no-PII guarantee are the load-bearing parts.
    """

    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp(prefix="kcps-usage-")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def _rec(self):
        return server.UsageRecorder(self.dir)

    def test_counts_split_owner_from_external(self):
        r = self._rec()
        r.record(path="/healthz", caller="10.0.0.1", owner=True)
        r.record(path="/tool.json", caller="10.0.0.2", owner=False)
        r.record(path="/tool.json", caller="10.0.0.3", owner=False)
        rep = r.report()
        day = rep["days"][-1]
        self.assertEqual(day["requests"], 3)
        self.assertEqual(day["owner_requests"], 1)
        self.assertEqual(day["external_requests"], 2)
        self.assertEqual(day["distinct_external_callers"], 2)
        self.assertEqual(day["by_path"]["/tool.json"], 2)

    def test_repeat_caller_counts_once(self):
        r = self._rec()
        for _ in range(5):
            r.record(path="/tool.json", caller="10.0.0.9", owner=False)
        self.assertEqual(r.report()["days"][-1]["distinct_external_callers"], 1)
        self.assertEqual(r.report()["days"][-1]["external_requests"], 5)

    def test_never_persists_ip_addresses(self):
        """The whole privacy contract in one assertion."""
        import re
        r = self._rec()
        r.record(path="/tool.json", caller="203.0.113.47", owner=False)
        blob = ""
        for name in os.listdir(self.dir):
            with open(os.path.join(self.dir, name)) as fh:
                blob += fh.read()
        self.assertNotIn("203.0.113.47", blob)
        self.assertFalse(re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", blob),
                         "an IP-shaped string reached disk")

    def test_report_strips_opaque_caller_hashes(self):
        r = self._rec()
        r.record(path="/tool.json", caller="10.0.0.4", owner=False)
        for day in r.report()["days"]:
            self.assertNotIn("_callers", day)

    def test_survives_unwritable_dir_without_raising(self):
        """Telemetry must never break a request."""
        r = self._rec()
        import shutil
        shutil.rmtree(self.dir)
        r.record(path="/tool.json", caller="10.0.0.5", owner=False)   # must not raise

    def test_client_name_is_bucketed_never_stored(self):
        """clientInfo.name is caller-supplied free text: only a fixed bucket
        may reach disk, whatever the client sends."""
        self.assertEqual(server.classify_client("claude-ai"), "claude")
        self.assertEqual(server.classify_client("Claude Code"), "claude-code")
        self.assertEqual(server.classify_client("some-new-agent"), "other")
        self.assertEqual(server.classify_client("claude-code"), "claude-code")
        self.assertEqual(server.classify_client("Cursor"), "cursor")
        self.assertEqual(server.classify_client("jane@example.com 203.0.113.47"), "other")
        for missing in (None, "", "   ", 7, {"a": 1}):
            self.assertEqual(server.classify_client(missing), "unknown")
        r = self._rec()
        r.record(path="/mcp", caller="10.0.0.6", owner=False, client="jane@example.com")
        blob = ""
        for name in os.listdir(self.dir):
            with open(os.path.join(self.dir, name)) as fh:
                blob += fh.read()
        self.assertNotIn("jane", blob)
        self.assertEqual(r.report()["days"][-1]["mcp_clients"], {"other": 1})

    def test_mcp_clients_counts_external_sessions_only(self):
        r = self._rec()
        r.record(path="/mcp", caller="10.0.0.7", owner=False, client="claude")
        r.record(path="/mcp", caller="10.0.0.7", owner=False, client="claude")
        r.record(path="/mcp", caller="10.0.0.8", owner=False, client="cursor")
        r.record(path="/mcp", caller="10.0.0.1", owner=True, client="claude")
        r.record(path="/mcp", caller="10.0.0.7", owner=False)      # a tools/call
        rep = r.report()
        self.assertEqual(rep["days"][-1]["mcp_clients"], {"claude": 2, "cursor": 1})
        self.assertEqual(rep["totals"]["mcp_sessions_by_client"], {"claude": 2, "cursor": 1})

    def test_reads_day_file_written_before_the_client_counter(self):
        """A deployed day file without `mcp_clients` must not break recording."""
        import time
        day = time.strftime("%Y-%m-%d", time.gmtime())
        with open(os.path.join(self.dir, f"usage-{day}.json"), "w") as fh:
            json.dump({"date": day, "requests": 1, "owner_requests": 0,
                       "external_requests": 1, "rate_limited": 0,
                       "by_path": {}, "by_action": {}, "_callers": []}, fh)
        r = self._rec()
        r.record(path="/mcp", caller="10.0.0.9", owner=False, client="claude")
        self.assertEqual(r.report()["days"][-1]["mcp_clients"], {"claude": 1})
        self.assertEqual(r.report()["days"][-1]["requests"], 2)

    def test_mcp_usage_labels(self):
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"clientInfo": {"name": "cursor-vscode", "version": "1"}}}
        self.assertEqual(server.mcp_usage(init), ("mcp:initialize", "cursor"))
        self.assertEqual(server.mcp_usage({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
                         ("mcp:initialize", "unknown"))
        self.assertEqual(server.mcp_usage({"jsonrpc": "2.0", "id": 2, "method": "tools/call"}),
                         ("mcp:tools/call", None))
        self.assertEqual(server.mcp_usage({"method": "x" * 500}), ("mcp:other", None))
        self.assertEqual(server.mcp_usage([init, {"method": "tools/list"}]), ("mcp:batch", "cursor"))
        for junk in (None, 3, "s", [], [1, 2], {"method": "initialize", "params": "x"}):
            server.mcp_usage(junk)                                   # must not raise

    def test_report_says_whether_it_is_recording(self):
        """An unwritable volume must not read as 'no traffic'."""
        self.assertIs(self._rec().report()["totals"]["recording"], True)
        blocker = os.path.join(self.dir, "a-file")
        with open(blocker, "w") as fh:
            fh.write("x")
        dead = server.UsageRecorder(os.path.join(blocker, "sub"))
        self.assertIs(dead.report()["totals"]["recording"], False)

    def test_usage_endpoint_404_when_disabled(self):
        """The live test server runs without KCPS_USAGE_DIR."""
        self.assertIsNone(server.USAGE)
