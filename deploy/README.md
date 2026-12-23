# Deploying the hosted API + MCP

Target: the secondlandings droplet that already runs inkcheck behind Caddy.
The service is a second compose project that joins inkcheck's `backend`
network; Caddy gets one more site block.

## One-time setup (droplet owner)

1. **DNS** — add an A record `permits-api.secondlandings.ai → 64.23.172.250` at Porkbun.
   `secondlandings.ai` has a wildcard pointing at Porkbun parking (207.207.210.x),
   so the explicit record is required; verify with `dig +short permits-api.secondlandings.ai`.
2. **Checkout** on the droplet:
   ```bash
   git clone https://github.com/chaoz23/king-county-permit-status /opt/king-county-permit-status
   ```
3. **Caddy** — inkcheck's Caddy mounts `<inkcheck checkout>/deploy/Caddyfile`
   read-only, so append our site block there and reload:
   ```bash
   cat /opt/king-county-permit-status/deploy/Caddyfile >> /opt/inkcheck/deploy/Caddyfile
   cd /opt/inkcheck && docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile
   ```
   (`/opt/inkcheck` is inkcheck's default `APP_DIR`; adjust if it lives elsewhere.)
   The `permits` upstream resolves because both compose projects share the
   `inkcheck_backend` network (override with `BACKEND_NETWORK=` if yours differs);
   our container also joins its own `egress` network for outbound portal traffic,
   since `inkcheck_backend` is internal.
4. **Start**:
   ```bash
   cd /opt/king-county-permit-status && docker compose up -d --build
   curl -s https://permits-api.secondlandings.ai/healthz
   ```
5. **Redeploys from GitHub** — reuse inkcheck's deploy key. In this repo's
   Settings → Secrets add `DROPLET_SSH_KEY`, `DROPLET_HOST`, `DROPLET_USER`
   (and the variable `APP_DIR=/opt/king-county-permit-status`). Then
   `.github/workflows/deploy.yml` redeploys on manual dispatch or a Release.

## After it's live

- Smoke: `curl 'https://permits-api.secondlandings.ai/api/lookup?q=1817+Morris+Ave+S,+Renton+WA'`
- MCP: point any Streamable-HTTP client at `https://permits-api.secondlandings.ai/mcp`
  (no auth). `server.json` is the MCP Registry manifest. `.github/workflows/publish-registry.yml`
  publishes it on a Release or by hand (`gh workflow run publish-registry.yml`) using GitHub
  OIDC, so no registry login or secret is needed — bump `version` in `server.json` first (the
  job skips if that version is already published). Glama reads the live server; mcptry copies
  the registry every 30 minutes.
- Rate limits are per client IP (30/min) and global (300/min); tune via env in `compose.yaml`.

## Caller telemetry (demand instrument)

Enabled by `compose.yaml`: `KCPS_USAGE_DIR=/var/lib/kcps` plus the named `usage`
volume. **The volume is load-bearing** — the container is `read_only: true` and
`/tmp` is tmpfs, so without it the recorder would silently write nowhere and
every `docker compose up -d --build` would wipe the history.

Set the owner token once on the droplet (`/opt/king-county-permit-status/.env`):

```
KCPS_OWNER_TOKEN=<a long random string>
```

**The owner token** lives in the repo secret `KCPS_OWNER_TOKEN`. Every deploy
writes it into `.env` in the app dir on the droplet (mode `0600`, other lines
kept), and compose reads it from there. The deploy refuses to run without the
secret, because with telemetry on and no token `/usage` would be served to
anyone. To rotate: `gh secret set KCPS_OWNER_TOKEN`, then redeploy.

**Read the numbers** — this is the point; an instrument nobody can read does not
get read (see the hosted inkcheck usage report, written since 2026-07-08 and
never opened):

```bash
curl -s -H "X-KCPS-Owner: $KCPS_OWNER_TOKEN" https://<host>/usage | python3 -m json.tool
```

Returns per-UTC-day `requests`, `owner_requests`, `external_requests`,
`distinct_external_callers`, `by_path`, `by_action`, `mcp_clients`,
`rate_limited`, plus all-time totals (including `mcp_sessions_by_client`). Without the token `/usage` is `403`; with telemetry off, `404`.

What is stored: **aggregates only**. No IP addresses, user agents, request IDs,
or query strings ever reach disk. Distinct-caller counts come from a salted
SHA-256 truncated to 12 hex chars, with the salt at `0600` in the usage dir, so
stored values are opaque and are not addresses. `/healthz` and `/` are counted
as owner traffic so our own uptime and source-health probes don't swamp the
external signal the gate actually asks about.

**Which agent hosts connect** — `mcp_clients` counts external MCP sessions per
client family (`claude`, `claude-code`, `cursor`, `openai`, `vscode`, …). An MCP
client names itself once, in `initialize`; that self-declared name is reduced
to a fixed bucket in `classify_client()` and anything unrecognised becomes
`other` (no name sent: `unknown`), so caller-supplied text never reaches disk.
It counts sessions opened, not requests: compare it with
`by_action["mcp:tools/call"]` to tell "connected and listed the tool" from
"actually looked something up". A large `other` means the bucket table in
`server.py` needs a new entry. REST callers (`/api/lookup`) send no client
name and are not classified.

Telemetry can never take the service down: if the volume is missing or
unwritable the recorder disables itself at construction and every call no-ops.
