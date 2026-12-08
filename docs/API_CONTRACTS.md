# ContextOps — API contracts v1.0

Status: seven design decisions locked; implementation untested. Companion to BRD, HLD, LLD and DATABASE. Local-first R1. Examples use illustrative identifiers; actual UUID fields require valid UUIDs. 47 REST endpoints (excluding health/docs), six MCP tools.

## 1. Common REST contract

Base `/api/v1`; JSON snake_case, UUID identifiers except opaque provider IDs, UTC ISO8601 timestamps. Pydantic v2 explicit DTOs, not ORM serialization. Direct resource responses; collections `{items,next_cursor,has_more}`. Default limit 20 max 100 unless specified; opaque validated cursors bound to identity and filters; created_at DESC/id DESC unless specified. HTTP 200 read/update, 201 created, 202 accepted (Location resource), 204 no body; 400 malformed cursor, 401 unauthenticated, 403 forbidden, 404 missing/inaccessible private resource, 409 conflict, 413 size, 415 media type, 422 validation, 429 rate limit, 500 internal, 502 upstream invalid, 503 unavailable, 504 timeout. RFC9457 application/problem+json: type `urn:contextops:problem:<code>`, title,status,detail,code,request_id, optional errors [{field,message,code}]. No secrets or raw provider errors.

Cookie contextops_session HttpOnly Secure (HTTPS), SameSite Lax. X-CSRF-Token for mutations, Origin validation; X-Request-ID correlation. Idempotency-Key where specified: scope tenant/user/operation, same key+same normalized request returns existing result, different request 409 IDEMPOTENCY_CONFLICT; reauthorize on replay; atomic concurrency protection. Never expose Celery IDs. Login 5/min account/IP, general 120/min employee, chat/upload/approval each 10/min initial configurable. Normal sync timeout 30s, LLM call 90s, active agent budget 180s. Health `/health/live`, `/health/ready` bounded PG/Valkey checks; no inference. FastAPI OpenAPI/docs/redoc; generate TS via openapi-typescript. SSE/MCP separately specified.

## 2. Identity (12 endpoints)

| Method | Path | Success | Input / behavior |
|---|---|---|---|
| GET | /auth/csrf | 200 | signed CSRF token, preauth nonce or session bound, no-store |
| POST | /auth/login | 200 | email,password; AuthResponse + cookie |
| POST | /auth/logout | 204 | revoke current session, clear cookie |
| GET | /auth/me | 200 | AuthResponse |
| POST | /auth/change-password | 204 | current_password,new_password; revoke all sessions, re-login |
| POST | /employees | 201 | email,full_name,role default EMPLOYEE; admin only |
| GET | /employees | 200 | q,role,status,limit,cursor; admin only |
| GET | /employees/{id} | 200 | admin only |
| PATCH | /employees/{id}/role | 200 | role; admin only |
| POST | /employees/{id}/deactivate | 200 | admin only |
| POST | /employees/{id}/reactivate | 200 | admin only |
| POST | /employees/{id}/reset-password | 200 | admin only; new temporary password |

UserResponse: id,tenant_id,email,full_name,role,status,must_change_password,created_at,last_login_at. TenantResponse: id,name,slug. AuthResponse: user,tenant,session_expires_at. Create/reset response includes employee,temporary_password,expires_at; displayed once, no-store, never log. No public signup. Bootstrap CLI `uv run contextops bootstrap-admin` securely prompts company/admin data, transactional and no overwrite. Argon2id, password 15–128 characters, temporary password expires 24h. Opaque 256-bit session token SHA256 at rest; absolute 24h, idle 2h, last-seen throttle 5min. Rotate CSRF on auth change. Mandatory password change permits only me/csrf/change/logout. Generic INVALID_CREDENTIALS 401, TEMPORARY_PASSWORD_EXPIRED 403, LAST_ACTIVE_ADMIN 409, duplicate email 409. Serialize last-admin checks on tenant row. Deactivate revokes sessions, requests cancellation and invalidates undispatched actions; reactivate does not restore them. Logout does not cancel accepted work. Admin cannot read private employee content.

Employee list filters use a case-insensitive name/email substring plus optional
role and status. Pages are ordered by `created_at DESC, id DESC`. The opaque
cursor is bound to the requesting administrator, tenant, and filters. Invalid
or mismatched cursors return `INVALID_CURSOR` (400). An inaccessible or missing
employee ID returns `EMPLOYEE_NOT_FOUND` (404). An employee who lacks the
administrator role receives `ADMIN_REQUIRED` (403). Mandatory password change
blocks employee endpoints with `PASSWORD_CHANGE_REQUIRED` (403).

Employee mutations require the session cookie, allowed Origin, and the current
`X-CSRF-Token`. Duplicate emails return `DUPLICATE_EMAIL` (409).
Self-demotion, self-deactivation, and admin self-reset return
`SELF_MANAGEMENT_FORBIDDEN` (403). Attempting to remove the last active admin
returns `LAST_ACTIVE_ADMIN` (409), which takes precedence. Administrators
change their own passwords through `POST /auth/change-password`.

Deactivation commits the inactive status, session revocation, active-execution
cancellation requests, undispatched action cancellation, and audit event
together. A durably recorded dispatch remains available for reconciliation.
Reactivation restores employee status while preserving former session and
work cancellation state.

## 3. Documents and knowledge (10 endpoints)

| Method | Path | Success | Input / behavior |
|---|---|---|---|
| POST | /documents | 202 | multipart file,name?,description?,visibility; Idempotency-Key |
| GET | /documents | 200 | q,visibility,status,limit,cursor |
| GET | /documents/{id} | 200 | document detail |
| DELETE | /documents/{id} | 204 | logical delete, async cleanup |
| GET | /documents/{id}/download | 200 | optional version_id, streamed PDF |
| GET | /documents/{id}/versions | 200 | paginated version metadata |
| POST | /documents/{id}/retry | 202 | Idempotency-Key; retry failed version |
| POST | /documents/{id}/reindex | 202 | Idempotency-Key; new version same source |
| POST | /knowledge/search | 200 | query,top_k,filters |
| POST | /knowledge/ask | 200 | question,filters; stateless synchronous |

Document detail and version history expose ingestion metadata for all company documents visible to the caller, including pending, failed, and historical versions. Private document metadata is visible only to the owner. Version history sorts by version number descending. The database metadata projection supports these reads independently of active file and chunk access. A version is active only if the document points to it and its status is READY.

Document list `q` is a case-insensitive substring of the document name. The status filter uses the effective document status, so a reindex in progress still matches READY when an active READY version exists. List cursors bind the caller and normalized filters. Version history cursors bind the caller and document ID.

Retry and reindex use the same key format as upload. Each operation scopes a key to the caller and binds it to the document ID. An authorized repeat returns the original 202 receipt, and use on another accessible document returns 409. Retry requires the latest version to have failed. Reindex requires an active READY version. Either operation returns `INGESTION_ALREADY_ACTIVE` while a version is pending or processing. A download defaults to the active source, falls back to the latest when there is no active source, and accepts an explicitly selected retained version.

Upload accepts a single `application/pdf` file up to 25,000,000 bytes. The upload key is 1–128 printable ASCII characters without spaces. The fingerprint combines the PDF checksum with the normalized filename basename, name, description, and visibility. An authorized repeat returns the original 202 receipt. A changed payload under the same key returns 409. Retrying an identical upload after logical deletion returns 404.

PDF only, 25MB, 200 pages, no OCR/encrypted/empty PDFs. Validate size/signature before acceptance, page count/text during ingestion. name max255 defaults filename stem; description max2000. COMPANY upload/manage admin only, read active employees; PRIVATE owner only including against admins. Visibility immutable. Upload transaction document/version/job/outbox/audit after storage; return id,name,visibility,status,active_version_id,latest_version_id,created_at and Location. Fingerprint includes file bytes and normalized metadata. Retry/reindex return document_id,version_id,version_number,status. Retry same failed version/config, new job generation; reindex new version/current config. One active ingestion per document. Existing READY version remains searchable until atomic activation. Effective status READY if active version exists; latest version independently exposes failure/progress. DocumentResponse: id,name,description,visibility,owner_user_id,status,active_version (id,version_number,page_count,chunk_count,file_size_bytes,indexed_at),latest_version (id,version_number,status,error_code),created_at,updated_at. Version list includes id,version_number,status,is_active,page_count,chunk_count,embedding_model,error_code,created_at,indexed_at. Poll active ingestion every 2s with backoff; no fabricated percentages. Download active or latest original if no active, optional retained authorized historical version; private no-store attachment. Deleted/unavailable 404. Delete immediately excludes retrieval and fences activation.

Search request query 1–2000 chars, top_k default5 max20, filters optional visibility and document_ids max50 (empty means no narrowing). Results: query,results [{chunk_id,document_id,document_version_id,document_name,section_path,page_references,content,rank,scores {vector_similarity,keyword_score,rrf_score,reranker_score}}],retrieval_mode,reranked,warnings. Nullable scores are ranking signals not confidence. Hybrid top20 each, RRF k60, optional rerank; vector/keyword-only fallback, both fail 503, no matches empty 200, auth fail closed. Ask response answer_status ANSWERED/PARTIAL/INSUFFICIENT_EVIDENCE,answer,citations [{citation_number,document_id,document_version_id,chunk_id,document_name,section_path,page_references}],retrieval_mode,warnings. No chat persistence or streaming. 120s total endpoint timeout, bounded citation repair; insufficient evidence 200. Shared RetrieveKnowledge internal use case; no self-HTTP. Errors DOCUMENT_NOT_FOUND/DOCUMENT_FILE_UNAVAILABLE 404, DOCUMENT_TOO_LARGE 413, UNSUPPORTED_FILE_TYPE 415, INVALID_PDF_SIGNATURE 422, INGESTION_ALREADY_ACTIVE/DOCUMENT_RETRY_NOT_ALLOWED/DOCUMENT_REINDEX_NOT_ALLOWED 409, RETRIEVAL_UNAVAILABLE/LLM_UNAVAILABLE 503, LLM_TIMEOUT 504, ANSWER_VALIDATION_FAILED 502. Async ingestion errors via status (PDF_PAGE_LIMIT_EXCEEDED, PDF_ENCRYPTED, NO_EXTRACTABLE_TEXT, PARSING_FAILED, EMBEDDING_FAILED).

## 4. Conversations and executions (10 endpoints)

| Method | Path | Success | Input / behavior |
|---|---|---|---|
| POST | /conversations | 201 | mode KNOWLEDGE/AGENT,title? |
| GET | /conversations | 200 | q,mode,limit,cursor; latest activity |
| GET | /conversations/{id} | 200 | metadata |
| PATCH | /conversations/{id} | 200 | title max200 |
| DELETE | /conversations/{id} | 204 | hide, cancel eligible work, cleanup |
| GET | /conversations/{id}/messages | 200 | latest page default50 max100; ascending sequence within page |
| POST | /conversations/{id}/messages | 202 | client_message_id UUID,content,context? |
| GET | /executions/{id} | 200 | authoritative state |
| GET | /executions/{id}/events | 200 | SSE |
| POST | /executions/{id}/cancel | 202/200 | cooperative cancellation; terminal 200 |

ConversationResponse id,title,mode,active_execution_id,created_at,updated_at,last_message_at. Mode immutable; default New conversation, first-message deterministic title. Private owner only. Message content max8000 chars; enforce model token budget separately without silent truncation. Optional typed context GMAIL_MESSAGE(message_id), GMAIL_THREAD(thread_id), GMAIL_INBOX; Agent mode only; bind to verified connection version at submission to prevent account substitution. Persist context and include in idempotency comparison. Transaction locks conversation, checks duplicate client_message_id and one active execution, persists message/execution/job/outbox. Response conversation_id,message_id,execution_id,status; Location execution. MessageResponse id,sequence_number,role,content,status,answer_status,execution_id,citations,created_at. Citations resolve current access, unavailable flag and no restricted metadata. Final assistant messages only persisted. ExecutionResponse id,conversation_id,input_message_id,assistant_message_id,status,pending_action_id,generation_attempt,error_code,cancel_requested,created_at,started_at,completed_at. Status QUEUED/RUNNING/AWAITING_APPROVAL/AWAITING_ACTION/COMPLETED/FAILED/CANCELLED. Rejection may still complete execution. Cancellation before dispatch only; in-flight writes may complete. Closing stream does not cancel work.

### SSE

Fetch-based authenticated SSE, Content-Type text/event-stream, Cache-Control no-cache,no-transform, X-Accel-Buffering no. Durable PG events: execution.queued, execution.started, retrieval.completed, tool.started, tool.completed, tool.failed, action.proposed, execution.awaiting_approval, execution.resumed, execution.awaiting_action, action.completed, message.completed, execution.completed, execution.failed, execution.cancelled. Payload includes execution_id and durable sequence_number; tool events include tool_call_id/tool_name, action events action_id, completion message_id and authoritative final content or fetch reference; sanitized errors. No hidden reasoning, prompts or incomplete tool args. Transient Valkey events message.delta (execution_id,generation_attempt,delta_sequence,delta), message.reset, stream.resync_required. Heartbeat comments 15s. Batch deltas 30–100ms. Last-Event-ID opaque composite cursor (durable sequence, transient position, generation attempt), scoped to execution; dedup both streams, discard stale generations, reload on gaps/expiry. Final message/citations/completion committed atomically before completion event. Provisional text replaced by validated final; one repair resets prior text, failure discards provisional. Approval cards fetched from Actions API. Close stream during approval if desired. Reauthorize every 30s and on reconnect; no DB connection held for stream lifetime. Max3 streams/user, reconnect 1–10s jitter. Durable retention7d terminal, transient15min terminal. Approval24h excluded from active180s budget. Errors CONVERSATION_NOT_FOUND/EXECUTION_NOT_FOUND 404, EXECUTION_ALREADY_ACTIVE/IDEMPOTENCY_CONFLICT/CONVERSATION_MODE_IMMUTABLE 409, MESSAGE_TOO_LONG 422, STREAM_LIMIT_EXCEEDED 429, INVALID_EVENT_CURSOR 400. Performance targets (unmeasured): acknowledgement200ms, first progress500ms, retrieval500ms, first token2–3s, simple answer10s, complex agent30s, history300ms.

## 5. Gmail and mailbox (7 endpoints)

| Method | Path | Success | Input / behavior |
|---|---|---|---|
| GET | /integrations | 200 | items of provider connection metadata |
| POST | /integrations/gmail/connect | 200 | no body; authorization_url,expires_at |
| GET | /integrations/gmail/callback | 303 | code,state or provider error |
| DELETE | /integrations/gmail | 204 | disconnect/revoke best effort |
| GET | /mail/messages | 200 | folder INBOX/SENT/UNREAD/ALL,q,limit default20 max50,cursor |
| GET | /mail/messages/{id} | 200 | normalized full email |
| GET | /mail/threads/{id} | 200 | bounded thread, limit/cursor |

Integration item provider GMAIL,status NOT_CONNECTED (derived)/CONNECTED/REAUTH_REQUIRED/DISCONNECTED,connection_id,provider_email,granted_scopes,connected_at,last_success_at,last_error_code. One account per employee. OAuth authorization code PKCE S256 offline, hashed single-use state10min, encrypted verifier, session binding, fixed callback, verify scopes/account, fence stale callbacks. Scopes gmail.readonly + gmail.compose. Callback redirects fixed `/integrations?provider=gmail&result=connected` or failed; no secrets in redirect/log. Refresh within60s, serialized per connection, version-fenced. Reconnect/disconnect increments connection version, invalidates undispatched actions; disconnect deletes credentials, best-effort revocation. Gmail is source of truth; no full replica, polling/webhooks, attachments download or mark-read mutation.

Mail summary id,thread_id,sender {name,email},subject,snippet,received_at,is_unread,has_attachments,labels. Full email adds recipients {to,cc,bcc} arrays of address objects,body_text,body_html,body_truncated,attachments metadata. HTML sanitized/isolated, remote images blocked; nested MIME decoded. Thread id,subject,message_count,messages,truncated,next_cursor; latest bounded page, chronological within page, max50; adapter pagination not native Gmail. Cursor binds employee/connection version/filters. Normal mail reads use MCP without LLM. AI briefing/summarize/reply shortcuts use conversation context. HTTPX pool, metadata concurrency5, provider timeout15s, overall read30s, body64KiB, bounded aggregate response. Errors GMAIL_NOT_CONNECTED/GMAIL_REAUTH_REQUIRED/GMAIL_SCOPE_INSUFFICIENT 409, GMAIL_MESSAGE_NOT_FOUND/GMAIL_THREAD_NOT_FOUND 404, INVALID_MAIL_CURSOR 400, GMAIL_RATE_LIMITED 429, GMAIL_UNAVAILABLE 503, GMAIL_INVALID_RESPONSE 502, GMAIL_TIMEOUT 504. Google testing/verification policies and actual API behavior require verification.

## 6. Actions (8 endpoints)

| Method | Path | Success | Input / behavior |
|---|---|---|---|
| POST | /actions | 201 | action_type,payload; Idempotency-Key; manual proposal |
| GET | /actions | 200 | status,action_type,origin,execution_id,limit,cursor; summaries |
| GET | /actions/{id} | 200 | authoritative detail |
| PATCH | /actions/{id} | 200 | expected_version_id,payload (full replacement) |
| POST | /actions/{id}/approve | 202 | version_id,payload_hash |
| POST | /actions/{id}/reject | 200 | version_id,payload_hash |
| POST | /actions/{id}/cancel | 200 | no body; only before dispatch |
| POST | /actions/{id}/reconcile | 202 | no body; UNCERTAIN only |

Types CREATE_EMAIL_DRAFT/SEND_EMAIL/REPLY_TO_THREAD; origins MANUAL/AGENT derived by backend. Send payload to,cc,bcc arrays of strings,subject,body. Draft same plus optional thread_id/reply_to_message_id (paired); reply requires both references,to,cc,subject,body (no bcc). Max20 recipients combined, subject500 chars, body32000 chars, plain text, no attachments/custom sender/headers/bulk/schedule. Send/reply require recipient, drafts may be incomplete. Validate addresses/header injection/thread membership. ActionResponse id,action_type,origin,status,execution_id,provider,sender_email,current_version {id,version_number,payload_hash,payload,citations},approval,outcome,created_at,expires_at,completed_at. Citations version-specific and current-access checked; edited content not automatically verified. Summary omits body. Dashboard counts optional later refinement, no extra endpoint locked.

Lifecycle PROPOSED -> AWAITING_APPROVAL -> APPROVED -> EXECUTING -> SUCCEEDED/FAILED/UNCERTAIN; REJECTED/EXPIRED/CANCELLED as eligible. Edit only awaiting approval, immutable new version, stale expected version409, no expiry extension. Approval/rejection bind exact current version and SHA256 canonical payload (action type,connection ID/version,schema version,normalized recipients,subject/body,provider refs). Approval validity24h from proposal. Lock row, verify owner/status/expiry/connection/version/hash, persist decision+state+job/outbox+audit atomically. Duplicate identical decision returns existing current state; conflicting409. Approve response action_id,approval_id,status,approved_version_id,approved_at. Agent resumes to enqueue action job then suspends AWAITING_ACTION; manual directly queues. Dedicated action worker only dispatches; revalidate active identity/connection/approval, persist attempt/stable operation identity, signed MCP grant. Outcome provider_message_id,provider_thread_id,provider_draft_id,error_code,completed_at. Agent continuation deterministic no LLM. Provider acceptance not delivery. Cancellation races serialized with dispatch; in-flight cannot guarantee cancellation. No public execute endpoint.

Stable RFC Message-ID helps reconciliation, not provider dedup. Retry only proven predispatch/nonexecution or definitive auth rejection with refresh; possible dispatch timeout/crash UNKNOWN -> UNCERTAIN. Reconcile read-only, confirmed matching operation SUCCEEDED, definitive nonexecution FAILED, absent/multiple/inconsistent matches remain UNCERTAIN. Bounded automatic cycles and manual reconcile; coalesce concurrent reconciliation jobs. No blind resend. Errors ACTION_NOT_FOUND 404; ACTION_VERSION_CONFLICT,ACTION_PAYLOAD_HASH_MISMATCH,ACTION_NOT_EDITABLE,ACTION_ALREADY_DECIDED,ACTION_EXPIRED,ACTION_CANNOT_CANCEL,ACTION_RECONCILIATION_NOT_ALLOWED,GMAIL_CONNECTION_CHANGED,GMAIL_REAUTH_REQUIRED 409; INVALID_ACTION_PAYLOAD,INVALID_REPLY_REFERENCE 422. Async errors via outcome/events.

## 7. MCP contracts

Official Python MCP SDK FastMCP, separate private service, Streamable HTTP over TLS, proposed stateless mode. SDK initialize/initialized/tools/list/tools/call; explicit compatible schema allowlist, no automatic exposure of unexpected tools. Separate service-level authorization for discovery, no Gmail credentials. No resources/prompts/sampling/elicitation R1. Structured content/output schema where SDK supports; success {status:SUCCESS,data,warnings}, error {status:ERROR,error:{code,message,retryable,outcome,retry_after_seconds?}}; MCP isError for tool errors, JSON-RPC for protocol errors. Outcome NOT_EXECUTED/CONFIRMED/UNKNOWN; retryable alone never authorizes write retry.

| Tool | Arguments | Result data | Gmail mapping |
|---|---|---|---|
| search_emails | query max2000,limit default10 max50,page_token? | messages summaries,next_page_token | messages.list + metadata gets |
| get_email | message_id | normalized full message | messages.get full |
| get_email_thread | thread_id,limit default20 max50,page_token? | thread_id,subject,message_count,messages,truncated,next_page_token | threads.get full |
| create_draft | draft payload from section 6 | draft_id,message_id,thread_id | drafts.create |
| send_email | send payload from section 6 | message_id,thread_id | messages.send |
| reply_to_thread | reply payload from section 6 | message_id,thread_id | messages.send with threadId |

MCP normalized message uses message_id rather than REST id; normalize address representation at boundary. MIME via standard email library; reply requires matching subject, In-Reply-To, References and threadId; fail safely rather than change approved payload. Stable RFC Message-ID from trusted metadata. Agent-visible tools: search_knowledge (internal), three MCP reads, propose_email_draft/propose_send_email/propose_reply (internal). No external write tool bound to LLM. Agent max10 read calls, parallel3, one write proposal; truncate tool evidence explicitly to context budget. Read gateway separate from restricted write gateway. No backend internal imports in MCP service; small shared versioned contracts/canonicalization test vectors.

### Authorization

Request-scoped headers Authorization: Bearer signed grant, X-Gmail-Access-Token, X-Request-ID. TLS; redact credentials, no mutable shared headers. Backend owns OAuth client secret/refresh tokens/signing private key; MCP verification public key and delegated access token only. RS256 JWT 60s, iss contextops-backend, aud contextops-gmail-mcp, sub user ID, tenant_id,connection_id,connection_version,execution_id (nullable for normal reads/manual writes),operation,payload_hash,jti,iat,exp, access-token fingerprint. Writes additionally action_id,action_version_id,operation_key,rfc_message_id. Bind normalized arguments for reads too. Backend checks persisted approval before issuing grant; MCP independently validates signature/algorithm/issuer/audience/time/operation/token fingerprint/payload hash/write claims, then atomically consumes JTI in PG ledger and commits before Gmail call. Replay rejected; new grant only under authoritative safe retry policy. No secrets in model, checkpoint or tool args. Delegated bearer token still has Google scopes; internal grant does not restrict Google itself. MCP role limited to replay ledger. Revalidate eligibility before dispatch; already delegated/in-flight operation cannot be guaranteed revoked.

Errors INVALID_EXECUTION_GRANT, EXECUTION_GRANT_EXPIRED, EXECUTION_GRANT_REPLAYED, OPERATION_NOT_AUTHORIZED, PAYLOAD_HASH_MISMATCH, CREDENTIAL_BINDING_MISMATCH, INVALID_TOOL_ARGUMENTS, GMAIL_ACCESS_TOKEN_EXPIRED, GMAIL_PERMISSION_DENIED, GMAIL_NOT_FOUND, GMAIL_RATE_LIMITED, GMAIL_UNAVAILABLE, GMAIL_TIMEOUT, GMAIL_OUTCOME_UNCERTAIN. Read retries bounded; write unknown outcomes reconcile. Transport loss after possible dispatch UNKNOWN even without structured response.

## 8. Implementation gates and open validation

Test each stage manually before advancing: identity/session/RLS; PDF upload and atomic indexing; retrieval degradation and leakage; grounded citation validation; chat idempotency/SSE reconnect/cancel; Gmail OAuth/read/MIME; MCP discovery/grant/replay/isolation; exact approval and concurrent dispatch; real draft/send/reply with controlled accounts; uncertain outcome fault injection. Use fake adapters plus real PG and controlled provider tests. No placeholder success endpoints. API counts exclude health/docs; admin audit endpoint still needs explicit contract in testing/implementation planning. Exact SDK versions, canonical serialization, OAuth policies, SSE cursor ordering, retention/FK cleanup and recovery races remain implementation validation points. See DATABASE.md API amendments. AWS/CI/CD deferred.
