# Hindsight Access

Issue a different API key to each agent. Choose which existing memory banks it can use and grant **recall**, **retain** and **reflect** independently for each bank. Manage keys at `/ext/access/`.

This independent [Hindsight OSS HTTP extension](https://hindsight.ai/oss/developer/extensions) runs inside the API process. It uses the existing PostgreSQL database and model configuration. It requires Hindsight **1.4.1**, the built-in `ApiKeyTenantExtension`, authenticated native MCP and the `public` bank schema. It occupies the HTTP extension slot.

![Key dashboard with a disposable demo key](docs/dashboard.png)

## Try it locally

Use an empty checkout with Docker Compose, uv and OpenSSL. Build the wheel locally. The Dockerfile installs that wheel offline into the official API image.

```sh
(umask 077; set -C; for name in ADMIN_KEY TENANT_KEY DB_PASSWORD; do
    echo "$name=$(openssl rand -hex 32)"
done > .env)
uv build --wheel
docker compose up -d --build
curl -fsS http://127.0.0.1:18888/health
```

Wait for the health check to pass. Compose binds to loopback and uses the mock LLM, local embeddings and a disposable PostgreSQL database. The mock provider returns canned data. Create a demo bank with the native tenant key.

```sh
. ./.env
curl -fsS -X PUT -H "Authorization: Bearer $TENANT_KEY" -H 'Content-Type: application/json' \
  -d '{}' http://127.0.0.1:18888/v1/default/banks/Workshop
```

Open [the dashboard](http://127.0.0.1:18888/ext/access/) and sign in with `ADMIN_KEY` from the local `.env`. Click **Create key**, enter a name, choose permissions and optionally set an expiry in local time. Save the agent token immediately. It is returned once. To change permissions or rotate a key, issue a replacement, switch clients and revoke the old one.

Run the tests in this **local mock stack only**. Integration tests create and delete temporary banks. Revoked or invalid key records remain visible until the demo database is discarded.

```sh
docker compose exec -T api python - < tests/test_mcp.py
docker compose exec -T api python - < tests/integration.py
docker compose down -v  # discard the demo database
```

## Connect an agent

Send `Authorization: Bearer <agent-token>` on each request. Keep any client certificate required at your ingress. Use TLS outside loopback. Store secrets in the client's secret store.

- **MCP** — `https://your-host/ext/access/mcp` via Streamable HTTP. The endpoint accepts JSON POSTs from native clients, supports initialize, ping, tools/list and tools/call, and uses stateless JSON responses. Clients sending a browser Origin, or requiring GET/SSE or OAuth, are unsupported. Each tool's `bank_id` enum contains only permitted banks. The server checks grants again on every call.
- **REST** — `https://your-host/ext/access/v1/default`. This deliberately small API uses the paths below. The native Hindsight API, MCP server and control plane keep their existing credentials. Agent keys have no access to those endpoints. Full SDK compatibility is outside this extension's scope.

| Method | REST path | JSON body |
| --- | --- | --- |
| GET | `/banks` | Only the granted bank IDs are listed |
| POST | `/banks/{bank_id}/memories` | `{"items":[{"content":"The workshop is blue."}]}` |
| POST | `/banks/{bank_id}/memories/recall` | `{"query":"Workshop color?"}` |
| POST | `/banks/{bank_id}/reflect` | `{"query":"What color is the workshop?"}` |

URL-encode bank IDs in REST paths. For MCP, use the original ID with `bank_id` and either `content` (retain) or `query` (recall and reflect). Retain accepts optional `context` and `tags`. REST accepts up to 16 items. Each receives a new document ID. Retrying a write can create duplicates. Queries accept `tags`, `budget` (low, mid, high) and `max_tokens` (1–8192). Reflect can reveal bank contents through its answers. Treat it as read permission. Grants cover whole banks, including future memories. Tags are filters, never access controls.

## Install on an existing instance

1. Back up your configuration. Install the locally built wheel in the API Python environment with `uv pip install --offline --no-deps dist/hindsight_access-0.1.0-py3-none-any.whl`, or use [the Helm example](docs/helm.md).
2. Keep your existing tenant secret. Set `HINDSIGHT_API_TENANT_EXTENSION=hindsight_api.extensions.builtin.tenant:ApiKeyTenantExtension` and `HINDSIGHT_API_TENANT_API_KEY` if using a new instance. Leave `HINDSIGHT_API_TENANT_MCP_AUTH_DISABLED` unset.
3. Set `HINDSIGHT_API_HTTP_EXTENSION=hindsight_access:Access` and supply a separate random `HINDSIGHT_API_HTTP_ADMIN_KEY` from a secret store (for example, generate with `openssl rand -hex 32`). Anyone with this secret can issue keys for every bank. Never distribute it to agents.
4. Restart the API. If the control plane shares its hostname, route `/ext/access` and `/ext/access/*` to the API with the path intact. Preserve authentication headers, enforce your usual mTLS policy, disable caching, limit request size and rate, and redact credentials and bodies in logs. Restrict management routes to trusted networks where possible.
5. Verify dashboard login, scoped access, denial on an ungranted operation and revocation. Recheck on every Hindsight upgrade. The plugin calls the memory engine and its internal pool directly.

At startup the database role must be able to create the `hindsight_access` schema and its `keys` table. No core tables are altered. The table stores a SHA-256 digest of each 256-bit random token, its short display prefix, metadata, grants and bank creation timestamps. Back up this schema with your database. Deleting or recreating a granted bank invalidates the entire key on the next authentication. `last_used_at` records successful authentication, including requests later denied by the grant check. Expiry and revocation block subsequent requests. Work already in progress can finish.

### Management API

Use the separate admin bearer token under `/ext/access/api`. The dashboard keeps it in memory for the page session. `GET /banks` lists existing bank IDs. `GET /keys` returns metadata only. `DELETE /keys/{uuid}` revokes a key and preserves its history. `POST /keys` returns `{"key":{...},"token":"..."}` once. Example request body:

```json
{
  "name": "Research assistant",
  "description": "Workshop notes",
  "grants": {"Workshop": ["recall", "reflect"], "Inbox": ["retain"]},
  "expires_at": "2030-01-01T00:00:00Z"
}
```

Omit `expires_at` for no expiry. To uninstall, remove the route and HTTP extension settings and restart the API. Keep the table for rollback. Restoring that configuration re-enables any unexpired, unrevoked keys.

MIT licensed. No remote build jobs.
