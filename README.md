# Hindsight Access

Issue one `ha_` API key per agent. Choose the MCP tools each key can use on each memory or knowledge bank. Manage keys at `/ext/access/`. This separate page shares the official Control Plane’s session, logo and theme. Access bundles [Inter and JetBrains Mono](src/hindsight_access/FONTS.txt) from the [1.4.1 Control Plane](https://github.com/hindsightai/hindsight/tree/v1.4.1/hindsight-control-plane/src/app/fonts). No custom Control Plane build is required.

This independent [Hindsight OSS extension](https://hindsight.ai/oss/developer/extensions) runs inside the API process. It uses the existing PostgreSQL database and model configuration. It requires Hindsight **1.4.1**, the `public` bank schema and stateless native MCP. It uses the HTTP, tenant, MCP and operation-validator extension slots.

## Try it locally

Use an empty checkout with Docker Compose and OpenSSL. Compose uses the `src/hindsight_access` package directly. It does not build or install a wheel.

```sh
(umask 077; set -C; for name in CP_ACCESS_KEY TENANT_KEY DB_PASSWORD; do
    echo "$name=$(openssl rand -hex 32)"
done > .env)
docker compose up -d --build
curl -fsS http://127.0.0.1:18888/health
```

Wait for the health check to pass. Compose uses Caddy only in the demo to serve the official Control Plane and API on the same loopback origin. The API uses the mock LLM, local embeddings and a disposable PostgreSQL database. The mock provider returns canned data. Create a demo bank with the native tenant key.

```sh
. ./.env
curl -fsS -X PUT -H "Authorization: Bearer $TENANT_KEY" -H 'Content-Type: application/json' \
  -d '{}' http://127.0.0.1:18888/v1/default/banks/Workshop
```

Open [the dashboard](http://127.0.0.1:18888/ext/access/) and follow the link to sign in through the Control Plane with `CP_ACCESS_KEY` from the local `.env`. An existing Control Plane session opens the dashboard directly. Click **Create key**, enter a name, choose permissions and optionally set a local expiry. Save the `ha_` agent token immediately because it is shown only once. Click **Edit** to change grants without changing the token. For rotation, issue a replacement, switch clients and revoke the old key.

Search keys by name, displayed prefix, description, bank or tool. Combine status, bank and tool filters to check permissions on a specific bank. Click a column heading to sort, or use the sort menu on mobile. Search and filtering run in the browser.

Run the tests only against this **local mock stack**. Integration tests create and delete temporary banks. Revoked or invalid key records stay visible until you discard the demo database.

```sh
docker compose exec -T api python - < tests/test_mcp.py
docker compose exec -T api python - < tests/integration.py
# Optional with Playwright and Chromium installed, before shutting down
python tests/dashboard.py
docker compose down -v  # discard the demo database
```

## Connect an agent

Send `Authorization: Bearer <agent-token>` with each request. Each `ha_` key has an explicit set of tool grants. Retain is asynchronous over MCP and synchronous over scoped REST. Keep any client certificate your ingress requires. Use TLS outside loopback. Store secrets in the client secret store.

- **MCP** — use `/mcp/` for multiple banks, `/mcp/{bank}/` for one memory bank and `/mcp/kb/{bank}/` for one knowledge bank. Hindsight limits which tools exist on each endpoint. The extension checks grants for each stateless request. The multi-bank endpoint lists an allowed `bank_id` enum per scoped tool. A client may need to reconnect to refresh its tool list after a change. The tenant key retains its normal Hindsight access.
- **REST** — use `https://your-host/ext/access/v1/default`. This is the only REST base path for `ha_` keys, not `/v1`. This small API exposes the paths below. The native Hindsight REST API and Control Plane keep their existing credentials and are not available to agent keys. Full SDK compatibility is outside this extension's scope.

| Method | REST path | JSON body |
| --- | --- | --- |
| GET | `/banks` | Only the granted bank IDs are listed |
| POST | `/banks/{bank_id}/memories` | `{"items":[{"content":"The workshop is blue."}]}` |
| POST | `/banks/{bank_id}/memories/recall` | `{"query":"Workshop color?"}` |
| POST | `/banks/{bank_id}/reflect` | `{"query":"What color is the workshop?"}` |

URL-encode bank IDs in REST paths. On `/mcp`, pass the original bank ID as `bank_id`. Calls to `/mcp/{bank}/` use the bank in the path and do not pass `bank_id`. Retain accepts optional `context` and `tags`. Recall and reflect accept `query`. On MCP, retain is asynchronous. It returns an operation ID and extraction runs in the background. A new memory becomes searchable after processing finishes. On scoped REST, retain is synchronous and returns when the write completes. REST accepts up to 16 items. Each item gets a new document ID. Retrying a write can create duplicates. Queries accept `tags`, `budget` (low, mid, high) and `max_tokens` (1–8192). Reflect can reveal bank contents through its answers, so treat it as read permission. Grants cover whole banks, including future memories. Tags are filters, never access controls.

## Tool permissions

The dashboard reads the registered MCP tools from Hindsight. Select tools separately for each bank. The same checks apply when a client calls a hidden tool directly. Treat destructive tools, configuration changes, directives, ingestion and session access as privileged. Granting `delete_bank` or `delete_knowledge_bank` can invalidate every key that refers to that bank.

- `list_banks` and `list_knowledge_banks` list only the banks selected for that tool, including in totals and pagination.
- `create_bank` and `create_knowledge_bank` are independent key-wide permissions. They accept a new ID only. Creation does not grant access to the new bank. An administrator can add it with **Edit** afterwards.
- `retain` and `sync_retain` use the same bounded note schema and assign fresh document IDs. `recall` and `reflect` keep the existing query schema. Other bank tools use their native argument schemas.
- For read-only reference documents, select `list_knowledge_documents`, `get_knowledge_document` and `search_knowledge_bank`. A linked memory bank's `reflect` can search a knowledge bank only if this key also has `search_knowledge_bank` there. Ordinary recall does not search linked documents.
- The demo uses the text embedding provider for knowledge banks. Production uses the operator's configured knowledge embedder.

## Install on an existing instance

1. Back up your configuration. Use `src/hindsight_access` directly as the `hindsight_access` package on the API Python path. Do not build or install a wheel. For Kubernetes, use [the Helm example](docs/helm.md).
2. Keep your existing tenant secret, or set `HINDSIGHT_API_TENANT_API_KEY` on a new instance. Set `HINDSIGHT_API_TENANT_EXTENSION=hindsight_access:AccessTenant`. Leave `HINDSIGHT_API_MCP_AUTH_TOKEN` and `HINDSIGHT_API_TENANT_MCP_AUTH_DISABLED` unset.
3. Set `HINDSIGHT_API_MCP_EXTENSION=hindsight_access:AccessMCP`, `HINDSIGHT_API_OPERATION_VALIDATOR_EXTENSION=hindsight_access:AccessValidator` and `HINDSIGHT_API_MCP_STATELESS=true`. Set `HINDSIGHT_API_HTTP_EXTENSION=hindsight_access:Access` and `HINDSIGHT_API_HTTP_ORIGIN=https://your-host` on the API. Use the exact public origin, including any non-default port and no trailing slash. Share the existing `HINDSIGHT_CP_ACCESS_KEY` secret with the API process. The key must be at least 32 characters, random and distinct from the tenant key. Keep it out of client code and agent settings.
4. Serve both applications on the same origin. Route `/ext/access` and `/ext/access/*` to the API with paths intact. Also route the native `/mcp` and `/mcp/*` endpoints to the API. Keep `/login` and `/api/auth/*` on the Control Plane. Forward cookies, Origin and authorization headers. Enforce your usual mTLS policy, disable caching, limit request size and rate, and redact credentials and bodies in logs. Restart the API. For an upgrade from 0.1.0, remove `HINDSIGHT_API_HTTP_ADMIN_KEY`. Existing agent keys and grants survive the upgrade.
5. Verify dashboard login, scoped REST and native MCP access, denial of ungranted operations and revocation. Recheck on every Hindsight upgrade. The plugin calls the memory engine and its internal pool directly.

At startup, the database role must be able to create the `hindsight_access` schema and create or alter its `keys` table. Upgrades add a `create_tools` array with an empty default. Existing keys gain no permissions. The extension does not alter core tables. The table stores a SHA-256 digest of each 256-bit random `ha_` token, its short display prefix, metadata, grants and bank creation timestamps. Back up this schema with your database. Deleting or recreating a granted bank invalidates the whole key on the next authentication. `last_used_at` records successful authentication, including requests later denied by the grant check. Expiry and revocation block later requests. Work already in progress can finish.

### Management API

All Control Plane users can manage keys across all banks. The dashboard uses the [signed 24-hour Control Plane session](https://github.com/hindsightai/hindsight/blob/v1.4.1/hindsight-control-plane/src/lib/auth/session.ts). The extension verifies the HttpOnly cookie and requires `X-Hindsight-Access: 1` on every request to `/ext/access/api`. Writes require the exact configured Origin. Sign out through the Control Plane to clear the browser cookie. Rotating the shared key and restarting both services invalidates old sessions. Issued agent tokens have their own expiry and revocation.

The native `/v1` REST API is still protected by Hindsight and is not available to `ha_` keys. The native `/mcp` and `/mcp/{bank}/` endpoints accept both the tenant key and scoped `ha_` keys. A GET probe to `/mcp` can return 200 before authentication. Test access with a POST `initialize` request. The tenant key keeps the full native tool set, including `list_banks`, and can access every bank. Keep agents away from the tenant key, the Control Plane session and any administrative credentials.

Under `/ext/access/api`, `GET /banks` lists existing IDs, their kinds, available tools by kind and destructive tool names. `PUT /keys/{uuid}/permissions` replaces the active key’s permissions with `{"grants": {...}, "create_tools": []}`. Omitted groups are cleared. At least one grant is required. Editing leaves the token, name and expiry in place. `GET /keys` returns metadata only. `DELETE /keys/{uuid}` revokes a key and keeps its history. `POST /keys` returns `{"key":{...},"token":"..."}` once. The token starts with `ha_`. The request body can grant different operations on each bank.

```json
{
  "name": "Research assistant",
  "description": "Workshop notes",
  "grants": {
    "Workshop": ["recall", "reflect", "get_bank_stats"],
    "Manuals": ["search_knowledge_bank", "get_knowledge_document"]
  },
  "create_tools": [],
  "expires_at": "2030-01-01T00:00:00Z"
}
```

Omit `expires_at` for no expiry. To uninstall the extension, remove the route and the `HINDSIGHT_API_HTTP_EXTENSION`, `HINDSIGHT_API_MCP_EXTENSION` and `HINDSIGHT_API_OPERATION_VALIDATOR_EXTENSION` settings. Never uninstall tenant authentication. Restore `HINDSIGHT_API_TENANT_EXTENSION=hindsight_api.extensions.builtin.tenant:ApiKeyTenantExtension`, restore your previous MCP configuration and restart the API. Keep the table for rollback. Restoring this configuration re-enables any unexpired, unrevoked keys.

MIT licensed. No remote build jobs.
