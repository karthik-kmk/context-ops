# Gmail OAuth for a controlled test account

1. In a Google Cloud test project, enable the Gmail API. Configure [Google Auth Platform branding and audience](https://developers.google.com/workspace/guides/configure-oauth-consent). For an external app in Testing, add the controlled account to Test users. Under Data Access select only [gmail.readonly and gmail.compose](https://developers.google.com/workspace/gmail/api/auth/scopes). Both are restricted. The compose scope permits sending mail, so use a dedicated test account. The consent check reads the account profile. Keep ACTIONS_ENABLED=false throughout read verification.
2. Create a [Web application OAuth client](https://developers.google.com/identity/protocols/oauth2/web-server). Register exactly `http://127.0.0.1:8000/api/v1/integrations/gmail/callback` as an authorized redirect URI for local testing. Use HTTPS outside local development. Keep the same hostname when logging in and returning from Google.
3. Supply the following backend environment variables privately. Generate the key once with `python -c "import secrets,base64; print(base64.b64encode(secrets.token_bytes(32)).decode())"` in a private terminal. Save it outside the repository and database. Losing it makes existing ciphertext unreadable. Never paste secrets into tickets, logs or shell history.

```dotenv
GMAIL_CLIENT_ID=<web client ID>
GMAIL_CLIENT_SECRET=<web client secret>
GMAIL_MASTER_KEY=<base64 key>
GMAIL_REDIRECT_URI=http://127.0.0.1:8000/api/v1/integrations/gmail/callback
AUTH_ALLOWED_ORIGINS='["http://127.0.0.1:5173"]'
```

Keep the existing tenant, CSRF and database settings. For local HTTP only, use `CONTEXTOPS_ENV=local` and `AUTH_ALLOW_INSECURE_COOKIE=true`. The first allowed origin is the fixed frontend destination. Disable query-string logging at every proxy and keep Uvicorn access logging off. Leaving all four Gmail variables empty disables OAuth.

## Operator verification

After starting the configured services manually, sign in as an active employee. From the normal Vite frontend at `http://127.0.0.1:5173` in that browser run the following without printing the authorization URL.

```js
await (async () => {
  const api = "/api/v1";
  const credentials = "include";
  const csrf = await fetch(api + "/auth/csrf", { credentials });
  const response = await fetch(api + "/integrations/gmail/connect", {
    method: "POST", credentials,
    headers: { "X-CSRF-Token": (await csrf.json()).csrf_token }
  });
  if (!response.ok) throw Error(String(response.status));
  location.assign((await response.json()).authorization_url);
})();
```

Expect 200 and a ten-minute authorization window. Consent should produce a 303 to `/integrations?provider=gmail&result=connected`. Inspect the destination even if the frontend route is unavailable. Denial should produce `result=failed`. Missing CSRF should return 403. [Gmail users.getProfile](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users/getProfile) identifies the mailbox by address and supplies no immutable account ID. Each connection requires fresh offline consent and a refresh token. A failed reconnect leaves prior credentials unchanged.

In a restricted application transaction with verified owner context, run this read-only check. Expect one CONNECTED row with two 12-byte nonces and ciphertext lengths above 16. Repeat with another employee's context and the original owner's ID to confirm zero rows.

```sql
SELECT c.user_id,c.status,c.connection_version,k.credential_version,
       octet_length(k.access_token_nonce),octet_length(k.refresh_token_nonce),
       octet_length(k.encrypted_access_token),octet_length(k.encrypted_refresh_token)
FROM integrations.connections c JOIN integrations.credentials k ON k.connection_id=c.id
WHERE c.user_id = '<original employee UUID>' AND c.provider='GMAIL';
```

For disposable verification without Google credentials run
`powershell.exe -NoProfile -File tests/integration/verify_database_transactions.ps1 -GmailVerification` from the repository root.

## Refresh and disconnect

With Gmail configured, sign in and run the following from the allowed frontend origin. Expect one Gmail item with status `NOT_CONNECTED` before consent or `CONNECTED` after consent. No credential fields should appear. Keep private mailbox metadata out of shared logs.

```js
const api = "/api/v1";
const credentials = "include";
const integrations = () => fetch(api + "/integrations", {credentials}).then(r => r.json());
(await integrations()).items.map(item => item.status)
```

Status reads do not contact Google. The backend calls `TokenProvider.access(owner)` with verified identity. It refreshes at 60 seconds remaining or less. Inspect `credential_version`, `last_refreshed_at` and `access_token_expires_at` in the owner transaction before and after a token request. Expect one increment for concurrent callers, with the same connection version. The disposable harness exercises expiry without exposing a token endpoint. Real mailbox reads are deferred. A transient failure permits a subsequent retry. After `invalid_grant`, expect `REAUTH_REQUIRED` until fresh consent.

To disconnect the controlled account, run the following only when ready to revoke its Google authorization.

```js
const csrf = await fetch(api + "/auth/csrf", {credentials}).then(r => r.json());
(await fetch(api + "/integrations/gmail", {
  method: "DELETE", credentials, headers: {"X-CSRF-Token": csrf.csrf_token}
})).status
```

Expect 204, including on repeat, and `DISCONNECTED` from the status check. The credential join above should now return zero rows. The connection version advances once. Earlier callbacks fail and internal token requests report `GMAIL_NOT_CONNECTED`. The old version invalidates pending grants and undispatched actions. Consumed grant records remain for replay protection. Worker-owned attempts keep their history. Already dispatched or uncertain actions cannot be recalled.

Valkey serializes consent and revocation for one employee separately from refresh. Locks expire after 60 seconds with a bounded acquisition wait. The backend renews ownership before revoking. The local transaction commits first. A 204 confirms local removal only. Network failure, loss of lock ownership or a process interruption may leave Google authorization active. [Google revocation](https://developers.google.com/identity/protocols/oauth2/web-server#tokenrevoke) can also take time to propagate. An already delegated request may finish and a delayed revocation can affect fresh consent. Check the Google account's third-party access settings if revocation is uncertain. Reconnect if necessary. There is no deferred retry against a newer connection.

## Private Gmail MCP initialization (Stage 10)

This check needs no Google account. Use a trusted local Docker host only. The internal Compose network isolates plaintext HTTP but offers no encryption against a privileged host or network peer. Require authenticated TLS and encrypted database transport before production or real token delegation. Never enable request header or body logging.

Set distinct random `CONTEXTOPS_MCP_PASSWORD` and `MCP_DISCOVERY_TOKEN` values in the ignored `.env` (generate each privately with `openssl rand -hex 32`). Run provisioning before migrating through V027, including on upgrades. Without a configured password a newly created MCP role stays NOLOGIN. Generate the key pair once in a private directory with restricted permissions. Keep existing keys on restart. The Gmail override mounts the private key in the backend. The agent override also mounts it in the interactive and optional action workers. MCP receives only the public key. Allow its UID 10001 to read that file and UID 10002 to read the public file.

```powershell
New-Item -ItemType Directory secrets -ErrorAction Stop
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out secrets/mcp-private.key
openssl pkey -in secrets/mcp-private.key -pubout -out secrets/mcp-public.pem
docker compose --profile db-tools run --rm db-provision
docker compose --profile gmail up -d --build gmail-mcp
@'
import os, httpx
url = "http://gmail-mcp:8000/mcp"
headers = {"Accept":"application/json, text/event-stream"}
init = dict(jsonrpc="2.0", id=1, method="initialize", params=dict(
    protocolVersion="2025-06-18", capabilities={}, clientInfo=dict(name="check", version="1")))
print(httpx.post(url, headers=headers, json=init).status_code)
headers["Authorization"] = "Bearer " + os.environ["MCP_DISCOVERY_TOKEN"]
print(httpx.post(url, headers=headers, json=init).json()["result"]["serverInfo"])
'@ | docker compose -f compose.yaml -f compose.gmail.yaml run --build --rm --no-deps -T backend python -
docker compose --profile gmail stop gmail-mcp
```

Expect 401 followed by ContextOps Gmail server information. No MCP host port is published. Discovery cannot call tools or carry delegated credentials. Compare `SELECT count(*) FROM integrations.mcp_execution_grants` as a local database administrator before and after discovery. Expect no change.

## Execution-scoped Gmail reads

Start PostgreSQL and Valkey and complete [provisioning through V027](../README.md#local-operator-startup-through-v027) first. Use `docker compose -f compose.yaml -f compose.gmail.yaml --profile gmail up -d --build backend gmail-mcp` for the API signer and MCP service. The service listens on the internal network shared with PostgreSQL and uses a separate egress bridge for Gmail HTTPS. The public inbox keeps its existing authenticated session path. For agent reads also include the retrieval and agent overlays, interactive worker and dispatcher as shown in the integrated startup guide.

With a controlled connected account and a verified running execution, obtain `gateway = gmail.agent_mail.for_execution(owner, execution_id)` inside the backend. Call `await gateway.list_messages(owner, query="in:inbox", limit=2)`, then use one returned item with `await gateway.get_message(owner, item.id)` and `await gateway.get_thread(owner, item.thread_id)`. Expect owner-only summaries, plain text and attachment metadata. An inactive execution or stale connection must prevent release of results. Never print mailbox content or access headers.

The allowlist contains only `search_emails`, `get_email` and `get_email_thread`. Both runtimes hash normalized arguments with defaults applied using compact, sorted, ASCII-escaped JSON and SHA-256. Each tool verifies and consumes a fresh grant before provider access. A committed JTI records consumption only. Run `uv run --project apps/backend python -m pytest -q tests/integration/test_mcp_reads.py` for controlled SDK checks including replay rejection. The disposable PostgreSQL harness remains at `tests/integration/verify_mcp.py`. Real Gmail verification is pending.

## Pending verification for Stage 15

- With operator-configured OAuth and a controlled account, verify consent, all three authorized reads, pagination and the existing inbox endpoints. Use protected transport for real tokens. Confirm invalid or replayed grants fail before Gmail access and disconnected accounts cannot read mail. Perform no Gmail writes.
- Verify authenticated production TLS and encrypted database transport separately. Local Compose uses plaintext HTTP.
- Use the [integrated Stage 15 checklist](../README.md#outstanding-stage-15-verification) for regression and separately authorized write checks. Include the [Stage 09 Gmail checks](../tasks/stage-09/TASK-09.05.md). The Stage 10 fixture and disposable database results cover only their focused scenarios.
