#!/usr/bin/env python3
"""Hosted, read-only HTTP front for lookup.py — MCP + REST + OpenAPI (#42).

Zero dependencies (stdlib only), like the rest of the repo. One process serves:

  POST /mcp            MCP Streamable HTTP (JSON-RPC 2.0): initialize,
                       tools/list, tools/call, ping. Stateless; no SSE stream.
  GET  /api/lookup?q=  the same lookup as `lookup.py --pipe`, as JSON
  GET  /openapi.json   OpenAPI 3.1 with typed component schemas
  GET  /llms.txt       plain-text orientation for agents
  GET  /tool.json      the CLI tool definition
  GET  /healthz        liveness + version + source-health summary

Every lookup is live against the municipal sources; results are cached for
KCPS_CACHE_TTL seconds (default 15 min) so repeated agent calls don't re-hit
portals. Per-IP and global rate limits protect the upstream portals, which is
the real scarce resource here.

Run:  python3 server.py            (KCPS_PORT=8080 by default)
Env:  KCPS_PORT, KCPS_HOST, KCPS_CACHE_TTL, KCPS_RATE_PER_MIN,
      KCPS_GLOBAL_RATE_PER_MIN, KCPS_TRUST_PROXY=1 (behind Caddy/nginx)
"""
from __future__ import annotations

import collections
import hashlib
import hmac
import json
import os
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import lookup  # noqa: E402

VERSION = "1.1.0"
SERVER_NAME = "king-county-permit-status"
TOOL_NAME = lookup.TOOL_SCHEMA["name"]
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_BODY = 64 * 1024

CACHE_TTL = int(os.environ.get("KCPS_CACHE_TTL", "900"))
RATE_PER_MIN = int(os.environ.get("KCPS_RATE_PER_MIN", "30"))
GLOBAL_RATE_PER_MIN = int(os.environ.get("KCPS_GLOBAL_RATE_PER_MIN", "300"))
TRUST_PROXY = os.environ.get("KCPS_TRUST_PROXY", "") == "1"
# Caller telemetry (demand instrument). Enabled when KCPS_USAGE_DIR is set.
# Aggregates only -- see UsageRecorder for the privacy contract.
USAGE_DIR = os.environ.get("KCPS_USAGE_DIR", "")
OWNER_TOKEN = os.environ.get("KCPS_OWNER_TOKEN", "")

# The function the server calls; tests patch this. It must be the UNSHAPED
# lookup: the cache holds the full set and shaping happens per request.
run_lookup = lookup.lookup_all


# --- cache + rate limit -----------------------------------------------------

class TTLCache:
    def __init__(self, ttl: int):
        self.ttl, self._d, self._lock = ttl, {}, threading.Lock()

    def get(self, key):
        with self._lock:
            hit = self._d.get(key)
            if hit and time.time() - hit[0] < self.ttl:
                return hit[1], int(time.time() - hit[0])
            self._d.pop(key, None)
            return None, None

    def put(self, key, value):
        with self._lock:
            if len(self._d) > 5000:
                self._d.clear()
            self._d[key] = (time.time(), value)


class RateLimiter:
    """Sliding one-minute window per key, plus a global window."""
    def __init__(self, per_key: int, global_limit: int):
        self.per_key, self.global_limit = per_key, global_limit
        self._hits = collections.defaultdict(collections.deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            for k in (key, "*"):
                dq = self._hits[k]
                while dq and now - dq[0] > 60:
                    dq.popleft()
            if len(self._hits[key]) >= self.per_key or len(self._hits["*"]) >= self.global_limit:
                return False
            self._hits[key].append(now)
            self._hits["*"].append(now)
            return True


# MCP clients name themselves in `initialize` (clientInfo.name). That string is
# caller-supplied free text, so it is NEVER stored: it is reduced to one of the
# fixed buckets below, or "other". First match wins, so order matters.
_CLIENT_FAMILIES = (
    ("claude-code", "claude-code"), ("claude code", "claude-code"),
    ("claude", "claude"), ("anthropic", "claude"),
    ("chatgpt", "openai"), ("openai", "openai"), ("codex", "openai"),
    ("cursor", "cursor"), ("windsurf", "windsurf"), ("codeium", "windsurf"),
    ("copilot", "copilot"), ("visual studio code", "vscode"), ("vscode", "vscode"),
    ("cline", "cline"), ("roo-c", "roo"), ("roo c", "roo"), ("continue", "continue"),
    ("goose", "goose"), ("gemini", "gemini"), ("jetbrains", "jetbrains"),
    ("librechat", "librechat"), ("openclaw", "openclaw"),
    ("inspector", "mcp-inspector"), ("mcp-remote", "mcp-remote"),
    ("glama", "registry-probe"), ("smithery", "registry-probe"),
    ("langchain", "langchain"), ("llamaindex", "llamaindex"),
    ("pydantic", "pydantic-ai"), ("smolagents", "smolagents"), ("zed", "zed"),
)
CLIENT_BUCKETS = frozenset(b for _, b in _CLIENT_FAMILIES) | {"other", "unknown"}
_MCP_METHODS = frozenset({"initialize", "ping", "tools/list", "tools/call"})


def classify_client(name) -> str:
    """clientInfo.name -> a fixed bucket. The raw string never leaves here."""
    if not isinstance(name, str) or not name.strip():
        return "unknown"
    low = name.lower()
    for needle, bucket in _CLIENT_FAMILIES:
        if needle in low:
            return bucket
    return "other"


def mcp_usage(msg) -> tuple[str | None, str | None]:
    """(action, client bucket) for one parsed /mcp body; telemetry labels only.

    `client` is set only when the body carries an `initialize`, so the
    per-client count is MCP sessions opened, not requests.
    """
    msgs = msg if isinstance(msg, list) else [msg]
    msgs = [m for m in msgs if isinstance(m, dict)]
    if not msgs:
        return None, None
    client = None
    for m in msgs:
        if m.get("method") == "initialize":
            params = m.get("params") if isinstance(m.get("params"), dict) else {}
            info = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
            client = classify_client(info.get("name"))
            break
    if isinstance(msg, list):
        return "mcp:batch", client
    method = msgs[0].get("method")
    return "mcp:" + (method if method in _MCP_METHODS else "other"), client


class UsageRecorder:
    """Daily UTC aggregate counters, so we can answer: is anyone calling this?

    Privacy contract (matches the hosted-checker posture elsewhere in the
    portfolio): we never persist IP addresses, user agents, request IDs, query
    strings, or any per-request record. Distinct-caller counts come from a
    salted hash truncated to 12 hex chars; the salt lives in the usage dir at
    0600 and is operator-controlled, so stored values are opaque and are not
    addresses. Only `path` (no query) and coarse outcome counts are kept.

    `mcp_clients` answers "which agent hosts connect": external MCP sessions
    per client family. The client's self-declared name is reduced to a fixed
    bucket by classify_client() before it gets here; anything unrecognised is
    "other", so caller-supplied text still never reaches disk.

    Writes are atomic (tmp + replace) so a crash cannot leave a torn file.
    """

    def __init__(self, directory: str):
        self.dir = directory
        self._lock = threading.Lock()
        self._day = None
        self._data = {}
        self._seen = set()          # salted hashes for today, in memory
        # Never let telemetry stop the service from booting: the container is
        # read_only, so a missing/unwritable volume must degrade to a no-op
        # rather than raise out of module import.
        try:
            os.makedirs(self.dir, exist_ok=True)
            self._salt = self._load_salt()
            self.enabled = True
        except OSError:
            self._salt, self.enabled = b"", False

    def _load_salt(self) -> bytes:
        path = os.path.join(self.dir, ".caller-salt")
        try:
            with open(path, "rb") as fh:
                existing = fh.read().strip()
            if existing:
                return existing
        except OSError:
            pass
        salt = os.urandom(32).hex().encode()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(salt)
        return salt

    def _path_for(self, day: str) -> str:
        return os.path.join(self.dir, f"usage-{day}.json")

    def _roll(self, day: str) -> None:
        """Load (or start) the counters for `day`. Caller holds the lock."""
        if self._day == day:
            return
        self._day, self._seen = day, set()
        try:
            with open(self._path_for(day), "r") as fh:
                self._data = json.load(fh)
            self._seen = set(self._data.get("_callers", []))
        except (OSError, ValueError):
            self._data = {"date": day, "requests": 0, "owner_requests": 0,
                          "external_requests": 0, "rate_limited": 0,
                          "by_path": {}, "by_action": {}, "mcp_clients": {},
                          "_callers": []}

    def record(self, *, path: str, caller: str, owner: bool,
               action: str | None = None, rate_limited: bool = False,
               client: str | None = None) -> None:
        if not self.enabled:
            return
        day = time.strftime("%Y-%m-%d", time.gmtime())
        digest = hashlib.sha256(self._salt + caller.encode()).hexdigest()[:12]
        with self._lock:
            self._roll(day)
            d = self._data
            d["requests"] += 1
            d["owner_requests" if owner else "external_requests"] += 1
            if rate_limited:
                d["rate_limited"] += 1
            d["by_path"][path] = d["by_path"].get(path, 0) + 1
            if action:
                d["by_action"][action] = d["by_action"].get(action, 0) + 1
            if client and not owner:
                if client not in CLIENT_BUCKETS:      # belt and braces
                    client = "other"
                mc = d.setdefault("mcp_clients", {})  # files written pre-counter
                mc[client] = mc.get(client, 0) + 1
            if not owner and digest not in self._seen:
                self._seen.add(digest)
                d["_callers"] = sorted(self._seen)
            d["distinct_external_callers"] = len(self._seen)
            d["last_seen"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            d.setdefault("first_seen", d["last_seen"])
            try:
                tmp = self._path_for(day) + ".tmp"
                with open(tmp, "w") as fh:
                    json.dump(d, fh)
                os.replace(tmp, self._path_for(day))
            except OSError:
                pass        # telemetry must never break a request

    def report(self, days: int = 90) -> dict:
        """Aggregate the last `days` files. Opaque caller hashes are stripped."""
        out, total, ext, distinct, clients = [], 0, 0, set(), {}
        try:
            names = sorted(n for n in os.listdir(self.dir)
                           if n.startswith("usage-") and n.endswith(".json"))
        except OSError:
            names = []
        for n in names[-days:]:
            try:
                with open(os.path.join(self.dir, n)) as fh:
                    d = json.load(fh)
            except (OSError, ValueError):
                continue
            distinct |= set(d.pop("_callers", []))
            total += d.get("requests", 0)
            ext += d.get("external_requests", 0)
            for k, v in (d.get("mcp_clients") or {}).items():
                clients[k] = clients.get(k, 0) + v
            out.append(d)
        return {"days": out, "totals": {
            "requests": total, "external_requests": ext,
            "distinct_external_callers_all_time": len(distinct),
            "mcp_sessions_by_client": clients,
            # False = the usage dir is unwritable and nothing is being
            # recorded; without this, that looks identical to "no traffic".
            "recording": self.enabled,
            "days_with_data": len(out)}}


CACHE = TTLCache(CACHE_TTL)
LIMITER = RateLimiter(RATE_PER_MIN, GLOBAL_RATE_PER_MIN)
USAGE = UsageRecorder(USAGE_DIR) if USAGE_DIR else None


def cached_lookup(query: str, limit=lookup.DEFAULT_LIMIT, since=None, types=None) -> dict:
    """The full result is cached once per query; shaping (limit/since/types +
    summary) is applied per request, so different views share one fetch."""
    key = " ".join(query.split()).lower()
    hit, age = CACHE.get(key)
    if hit is None:
        hit = run_lookup(query)
        age = 0
        if hit.get("action") != "reject":
            CACHE.put(key, hit)
        cached = False
    else:
        cached = True
    shaped = lookup.shape_result(hit, limit=limit, since=since, types=types)
    return {**shaped, "cached": cached, "cache_age_s": age}


run_contractor = lookup.lookup_contractor


def cached_contractor(name, license_no, limit=lookup.DEFAULT_LIMIT, since=None, types=None) -> dict:
    key = "contractor|" + " ".join((name or "").split()).lower() + "|" + (license_no or "").strip().upper()
    hit, age = CACHE.get(key)
    if hit is None:
        hit = run_contractor(name, license_no, limit=None)
        age = 0
        if hit.get("action") != "reject":
            CACHE.put(key, hit)
        cached = False
    else:
        cached = True
    shaped = lookup.shape_result(hit, limit=limit, since=since, types=types)
    return {**shaped, "cached": cached, "cache_age_s": age}


def parse_shaping(args: dict) -> tuple:
    """(limit, since, types) from MCP arguments or REST query params; bad
    values fall back to defaults rather than failing the call."""
    limit = args.get("limit", lookup.DEFAULT_LIMIT)
    try:
        limit = None if limit in (None, "", "all") else max(0, int(limit))
    except (TypeError, ValueError):
        limit = lookup.DEFAULT_LIMIT
    since = args.get("since") or None
    if since and not isinstance(since, str):
        since = None
    types = args.get("types")
    if isinstance(types, str):
        types = [t.strip() for t in types.split(",") if t.strip()]
    elif not isinstance(types, list):
        types = None
    return limit, since, (types or None)


# --- documents --------------------------------------------------------------

def _permit_schema() -> dict:
    return lookup.TOOL_SCHEMA["output_schema"]["properties"]["permits"]["items"]


def openapi() -> dict:
    out = lookup.TOOL_SCHEMA["output_schema"]
    result_props = {k: v for k, v in out["properties"].items() if k != "permits"}
    result_props["permits"] = {"type": "array", "items": {"$ref": "#/components/schemas/Permit"}}
    result_props["cached"] = {"type": "boolean", "description": "The underlying lookup came from the server's short TTL cache (shaping is always fresh)"}
    result_props["cache_age_s"] = {"type": "integer"}
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "King County Permit Status",
            "version": VERSION,
            "description": ("Live building-permit history and status for any King County, WA "
                            "address, parcel or permit number, across 20 city systems plus the "
                            "county and WA L&I. Read-only. Source: "
                            "github.com/chaoz23/king-county-permit-status (MIT)."),
        },
        "servers": [{"url": "/"}],
        "paths": {
            "/api/lookup": {"get": {
                "operationId": "lookupPermits",
                "summary": "Permit history + status for an address, parcel or permit number",
                "parameters": [
                    {"name": "q", "in": "query", "required": False,
                     "schema": lookup.TOOL_SCHEMA["input_schema"]["properties"]["query"]},
                    {"name": "contractor", "in": "query", "required": False, "schema": {"type": "string"},
                     "description": "Contractor company name — pull history across MyBuildingPermit cities (use instead of q)"},
                    {"name": "license", "in": "query", "required": False, "schema": {"type": "string"},
                     "description": "WA L&I license number — same search by license"},
                    {"name": "limit", "in": "query", "required": False,
                     "schema": {"type": "integer", "minimum": 0, "default": lookup.DEFAULT_LIMIT},
                     "description": "Max permits returned, newest first; summary always covers the whole matched set"},
                    {"name": "since", "in": "query", "required": False,
                     "schema": {"type": "string", "format": "date"},
                     "description": "Only permits applied/issued on or after YYYY-MM-DD"},
                    {"name": "types", "in": "query", "required": False,
                     "schema": {"type": "string"},
                     "description": "Comma-separated case-insensitive substrings matched against permit type"},
                ],
                "responses": {
                    "200": {"description": "Lookup result", "content": {"application/json": {
                        "schema": {"$ref": "#/components/schemas/LookupResult"}}}},
                    "400": {"description": "Missing or blank q"},
                    "429": {"description": "Rate limited (per-IP or global)"},
                },
            }},
            "/mcp": {"post": {
                "operationId": "mcp",
                "summary": "MCP Streamable HTTP endpoint (JSON-RPC 2.0); exposes the same lookup as a tool",
                "responses": {"200": {"description": "JSON-RPC response"}},
            }},
            "/healthz": {"get": {"operationId": "health", "summary": "Liveness + last source-health sweep",
                                 "responses": {"200": {"description": "ok"}}}},
        },
        "components": {"schemas": {
            "Permit": _permit_schema(),
            "LookupResult": {"type": "object", "properties": result_props,
                             "required": list(out.get("required", []))},
        }},
    }


def llms_txt(base: str) -> str:
    return f"""# King County Permit Status

Live building-permit history and status for King County, WA — any address,
10-digit parcel number, or permit number. Read-only, no auth, MIT.

- MCP (Streamable HTTP): POST {base}/mcp — tool `{TOOL_NAME}` with one string arg `query`
- REST: GET {base}/api/lookup?q=<address|parcel|permit>
- OpenAPI: {base}/openapi.json · CLI tool definition: {base}/tool.json
- Vendor map (which system each King County city runs, how it is queried): {base}/vendor-map · {base}/vendor-map.json
- Health: {base}/healthz

What you get: `permits[]` (permit_number, type, status, is_open, dates, address,
jurisdiction, record_url), `jurisdiction` (derived from the city-limits polygon, not the
mailing city), `trust_level`, `next_step` when a city needs a manual portal visit,
`parcel_id` (county-namespaced), `cite_as`.

Coverage: 20 of 39 King County cities live (MyBuildingPermit, Tyler EnerGov/Civic
Access, Accela, eTRAKiT, SmartGov, LAMA, Seattle + Bellevue open data), plus
unincorporated King County and WA L&I electrical. Per-city scorecard and limits:
https://github.com/chaoz23/king-county-permit-status#readme

Please cite results using the `cite_as` field. Rate limit: {RATE_PER_MIN}/min per client.
"""


def vendor_map() -> dict | None:
    try:
        with open(os.path.join(ROOT, "vendor_map.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def vendor_map_html(m: dict) -> str:
    """A plain, dependency-free table view of vendor_map.json (#27)."""
    import html as _h
    rows = []
    for r in m["rows"]:
        how = _h.escape(r["mechanism"] or "")
        if r.get("tracking_issue"):
            how += f' — <a href="{_h.escape(r["tracking_issue"])}">issue</a>'
        elec = ("city (searched)" if r["electrical_authority"] == "city" and r["electrical_searched"]
                else "city — gap" if r["electrical_authority"] == "city" else "WA L&I")
        d = r.get("records_at_qc_address")
        depth = f"{d['live']} / {d['index']}" if d else "—"
        portal = f'<a href="{_h.escape(r["portal"])}">portal</a>' if r.get("portal") else "—"
        rows.append(f"<tr class='{r['status']}'><td>{_h.escape(r['city'])}</td><td>{r['status']}</td>"
                    f"<td>{_h.escape(r['system'])}</td><td>{how}</td><td>{elec}</td><td>{depth}</td><td>{portal}</td></tr>")
    t = m["tally"]
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_h.escape(m['title'])}</title>
<style>body{{font:15px/1.45 system-ui,sans-serif;margin:2rem auto;max-width:1200px;padding:0 1rem;color:#222}}
table{{border-collapse:collapse;width:100%;font-size:14px}}th,td{{border:1px solid #ddd;padding:.4rem .5rem;vertical-align:top;text-align:left}}
th{{background:#f4f4f4;position:sticky;top:0}}tr.live td:nth-child(2){{color:#1a7f37;font-weight:600}}tr.blocked td:nth-child(2){{color:#b35900;font-weight:600}}
tr.indexed td:nth-child(2){{color:#555}}code{{background:#f4f4f4;padding:0 .25rem}}</style></head><body>
<h1>{_h.escape(m['title'])}</h1>
<p>{m['cities']} King County cities: <b>{t['live']} live</b> (searched by the tool), {t['blocked']} blocked, {t['indexed']} with no portal.
Every parcel also has issued-permit history in the King County Assessor index. Generated from the tool's own adapter config;
machine-readable at <a href="/vendor-map.json">/vendor-map.json</a>. Query any address live: <code>GET /api/lookup?q=…</code> or the MCP tool.</p>
<table><thead><tr><th>City</th><th>Status</th><th>System</th><th>How it is queried / why not</th><th>Electrical</th><th>Records @ QC address (live / index)</th><th>Portal</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
<p><small>Recipes and recon notes: <a href="{_h.escape(m['recipes'])}">docs</a> · <a href="{_h.escape(m['tool'])}">source (MIT)</a> · routing data verified {_h.escape(str(m['routing_data_verified']))}</small></p>
</body></html>"""


def health() -> dict:
    out = {"ok": True, "service": SERVER_NAME, "version": VERSION,
           "cache_ttl_s": CACHE_TTL, "rate_per_min": RATE_PER_MIN}
    try:
        with open(os.path.join(ROOT, "source_health.json")) as f:
            sh = json.load(f)
        out["source_health"] = {"checked_at": sh.get("checked_at"), "summary": sh.get("summary")}
    except (OSError, ValueError):
        out["source_health"] = None
    return out


# --- MCP (JSON-RPC 2.0) ------------------------------------------------------

def mcp_tool_definition() -> dict:
    s = lookup.TOOL_SCHEMA
    return {
        "name": TOOL_NAME,
        "title": "King County permit status",
        "description": s["description"],
        "inputSchema": s["input_schema"],
        "outputSchema": s["output_schema"],
        "annotations": {"readOnlyHint": True, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": True},
    }


def _rpc_error(id_, code, message):
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def handle_rpc(msg: dict) -> dict | None:
    """One JSON-RPC message → response dict, or None for notifications."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _rpc_error(None, -32600, "Invalid Request")
    method, id_, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method and "id" not in msg:          # notification
        return None
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return {"jsonrpc": "2.0", "id": id_, "result": {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": VERSION},
            "instructions": ("Call king_county_permit_status with an address, parcel or permit "
                             "number. Results are live; cite them with the cite_as field. "
                             "If next_step is present, follow it instead of guessing a portal."),
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": id_, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": id_, "result": {"tools": [mcp_tool_definition()]}}
    if method == "tools/call":
        name = params.get("name")
        if name != TOOL_NAME:
            return _rpc_error(id_, -32602, f"Unknown tool: {name}")
        args_ = params.get("arguments") or {}
        query = args_.get("query")
        contractor, license_no = args_.get("contractor"), args_.get("license")
        limit, since, types = parse_shaping(args_)
        if (isinstance(contractor, str) and contractor.strip()) or (isinstance(license_no, str) and license_no.strip()):
            result = cached_contractor(contractor, license_no, limit, since, types)
        elif not isinstance(query, str) or not query.strip():
            return {"jsonrpc": "2.0", "id": id_, "result": {
                "isError": True,
                "content": [{"type": "text", "text": "query (string) or contractor/license is required"}]}}
        else:
            result = cached_lookup(query, limit, since, types)
        return {"jsonrpc": "2.0", "id": id_, "result": {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
            "structuredContent": result,
        }}
    return _rpc_error(id_, -32601, f"Method not found: {method}")


# --- HTTP ------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = f"{SERVER_NAME}/{VERSION}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):   # no query strings in logs (addresses are PII-ish)
        sys.stderr.write("%s %s %s\n" % (self.address_string(), self.command,
                                         self.path.split("?")[0]))

    def _client(self) -> str:
        if TRUST_PROXY:
            fwd = self.headers.get("X-Forwarded-For")
            if fwd:
                return fwd.split(",")[0].strip()
        return self.client_address[0]

    def _is_owner(self) -> bool:
        """Owner/monitoring traffic, excluded from the external-caller count.

        Either the owner token, or our own uptime + source-health probes which
        hit the health endpoints every few minutes and would otherwise swamp
        the very signal this telemetry exists to measure.
        """
        tok = self.headers.get("X-KCPS-Owner", "")
        if OWNER_TOKEN and tok and hmac.compare_digest(tok, OWNER_TOKEN):
            return True
        return (urllib.parse.urlsplit(self.path).path.rstrip("/") or "/") in ("/", "/healthz")

    def _record(self, status: int) -> None:
        if USAGE is None:
            return
        try:
            USAGE.record(path=urllib.parse.urlsplit(self.path).path.rstrip("/") or "/",
                         caller=self._client(), owner=self._is_owner(),
                         action=getattr(self, "_usage_action", None),
                         client=getattr(self, "_usage_client", None),
                         rate_limited=(status == 429))
        except Exception:
            pass          # a demand instrument must never break the service
        finally:
            # One handler instance serves every request on a kept-alive
            # connection; never let one request's labels leak into the next.
            self._usage_action = self._usage_client = None

    def _send(self, status: int, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else (
            body.encode() if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode())
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        self._record(status)

    def _base(self) -> str:
        proto = self.headers.get("X-Forwarded-Proto", "http") if TRUST_PROXY else "http"
        return f"{proto}://{self.headers.get('Host', 'localhost')}"

    def do_OPTIONS(self):
        self._send(204, b"", extra={
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, Accept, Mcp-Session-Id, MCP-Protocol-Version"})

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        path = url.path.rstrip("/") or "/"
        if path in ("/", "/healthz"):
            return self._send(200, health())
        if path == "/openapi.json":
            return self._send(200, openapi())
        if path == "/usage":
            if USAGE is None:
                return self._send(404, {"error": "telemetry not enabled"})
            if OWNER_TOKEN:
                tok = self.headers.get("X-KCPS-Owner", "")
                if not tok or not hmac.compare_digest(tok, OWNER_TOKEN):
                    return self._send(403, {"error": "owner token required"})
            return self._send(200, USAGE.report())
        if path == "/tool.json":
            return self._send(200, lookup.TOOL_SCHEMA)
        if path == "/llms.txt":
            return self._send(200, llms_txt(self._base()), "text/plain; charset=utf-8")
        if path == "/vendor-map.json":
            vm = vendor_map()
            return self._send(200, vm) if vm else self._send(404, {"error": "vendor map not built"})
        if path == "/vendor-map":
            vm = vendor_map()
            return (self._send(200, vendor_map_html(vm), "text/html; charset=utf-8") if vm
                    else self._send(404, {"error": "vendor map not built"}))
        if path == "/mcp":
            return self._send(405, {"error": "SSE stream not offered; POST JSON-RPC to /mcp"},
                              extra={"Allow": "POST, OPTIONS"})
        if path == "/api/lookup":
            qs = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
            q = qs.get("q", "")
            contractor, license_no = qs.get("contractor", ""), qs.get("license", "")
            if not q.strip() and not contractor.strip() and not license_no.strip():
                return self._send(400, {"error": "q (or contractor / license) is required"})
            if not LIMITER.allow(self._client()):
                return self._send(429, {"error": "rate limited"}, extra={"Retry-After": "60"})
            limit, since, types = parse_shaping(qs)
            if contractor.strip() or license_no.strip():
                result = cached_contractor(contractor, license_no, limit, since, types)
            else:
                result = cached_lookup(q, limit, since, types)
            return self._send(200, result)
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path.rstrip("/")
        if path != "/mcp":
            return self._send(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self._send(413, {"error": "body too large"})
        raw = self.rfile.read(length) if length else b""
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self._send(400, _rpc_error(None, -32700, "Parse error"))
        self._usage_action, self._usage_client = mcp_usage(msg)
        if isinstance(msg, dict) and msg.get("method") == "tools/call":
            if not LIMITER.allow(self._client()):
                return self._send(429, _rpc_error(msg.get("id"), -32000, "rate limited"),
                                  extra={"Retry-After": "60"})
        if isinstance(msg, list):                      # batch
            responses = [r for r in (handle_rpc(m) for m in msg) if r is not None]
            return self._send(200, responses) if responses else self._send(202, b"")
        response = handle_rpc(msg)
        if response is None:                           # notification
            return self._send(202, b"")
        return self._send(200, response)


def serve(host: str | None = None, port: int | None = None) -> ThreadingHTTPServer:
    host = host or os.environ.get("KCPS_HOST", "0.0.0.0")
    port = int(port if port is not None else os.environ.get("KCPS_PORT", "8080"))
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    return httpd


if __name__ == "__main__":
    httpd = serve()
    print(f"{SERVER_NAME} {VERSION} listening on {httpd.server_address[0]}:{httpd.server_address[1]} "
          f"(cache {CACHE_TTL}s, {RATE_PER_MIN}/min per client)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
