# ContextOps — Low-Level Design

**Version:** 1.0 | **Release:** R1 | **Status:** Nine design decisions agreed; implementation pending

Companion to HLD v1.1. This is implementation guidance for Codex, not a claim of working software. DATABASE.md and API_CONTRACTS.md will define exact DDL, constraints, request/response schemas and event contracts. Numeric defaults below are configurable starting points, not measured guarantees.

## 1. Backend structure and dependency rules

Python 3.12, FastAPI, Pydantic 2, SQLAlchemy 2, Psycopg 3, uv, Ruff, mypy, pytest. Feature-first hexagonal modular monolith; separate API, worker and dispatcher runtimes share the codebase. Gmail MCP is a separate service.

```text
apps/backend/src/contextops/
  modules/{identity,documents,retrieval,agent,integrations,actions,audit}/
    domain/                 # entities, enums, policies, exceptions
    application/            # ports, use_cases, services, DTOs
    adapters/inbound/       # routers, schemas, tasks
    adapters/outbound/      # repositories, ORM, provider adapters
  shared/{database,security,messaging,streaming,llm,observability}/
  shared/config.py
  shared/exceptions.py
  bootstrap/{container,api,worker,dispatcher}.py
  main.py
apps/gmail-mcp/
apps/web/
database/migrations/
infra/docker/
tests/{e2e,evaluations}/
```

Domain is framework-independent. Application depends on domain and meaningful Protocol ports; adapters implement ports; bootstrap wires constructor injection. Use `execute(command, context)` use cases. No generic base repositories, third-party DI framework or mandatory empty layers. Separate ORM mappings from core domain entities; lightweight read projections are fine. Cross-module calls use application interfaces; explicit authorized retrieval joins are permitted. Repositories never commit independently. Unit of Work owns transactions and shared session. No external network or inference calls inside long-lived transactions.

**Flyway is the exclusive schema owner:** versioned SQL for extensions, tables, indexes, constraints, functions, grants, RLS and LangGraph checkpoint schema. SQLAlchemy is CRUD only; never use create_all/drop_all, Alembic or automatic checkpointer setup, even in tests. Applied migrations immutable; forward fixes; disable clean for persistent environments. Migrator owns DDL; application roles restricted, no RLS bypass. Pin checkpointer version and reproduce its schema/migration metadata through Flyway; verify compatibility and mapping drift.

## 2. Identity and authentication

Identity owns Tenant, User, Session. One tenant, one role per user (ADMIN/EMPLOYEE), ACTIVE/INACTIVE status. Tenant-aware IDs and constraints from day one. No public registration. Bootstrap CLI `contextops bootstrap-admin` prompts securely, idempotent without overwriting. Admin creates employees with one-time displayed, expiring temporary password; hash at rest, mandatory change, no invitation mail infrastructure. Serialize admin demotion/deactivation to preserve at least one active admin.

Argon2id password hashing; opaque `secrets.token_urlsafe(32)` session token, SHA-256 hash in PostgreSQL. HttpOnly, Secure, SameSite=Lax cookie; explicit local HTTP development exception only. Absolute expiry 24h, idle 2h; concurrent sessions allowed. Logout revokes current session; password change/reset and deactivation revoke all. Validate active tenant/user, current role, session validity and mandatory password-change restriction on every request. CSRF token and origin checks for mutations; Valkey rate limiting. Gmail OAuth is separate.

Trusted immutable AuthContext: tenant_id, user_id, role, session_id. Worker ExecutionContext reconstructs current identity from persisted job owner, not browser session or serialized role. RLS transaction-local `set_config('app.tenant_id', ..., true)` and user ID; restricted non-owner roles, pooled connection isolation. Define narrowly scoped pre-auth lookup and maintenance paths in database design. Admin never bypasses private resource ownership. Recheck active identity before external dispatch; in-flight operations cannot be recalled.

Use cases: bootstrap, login/logout/me, change password, create/list/deactivate/reactivate employee, update role, reset password. Routes: `/api/v1/auth/{login,logout,me,csrf,change-password}`, `/api/v1/employees` and employee-specific role/deactivate/reactivate/reset-password operations. Ports: user/tenant/session repositories, password hasher.

Employee administration requires an active administrator session with its
password-change requirement satisfied. Mutations lock the tenant, revalidate
the actor and session, then lock the target. Admins cannot demote or
deactivate themselves or reset their own password through employee
administration. Self-service password changes use the auth endpoint.
A last-active-admin removal returns a conflict. Create and reset generate a
temporary password, hash it off the event loop before locking, and return it
once with a 24-hour expiry and no-store caching.

Deactivation atomically records inactive status, revokes sessions, requests
cancellation of active executions, cancels undispatched actions and their
prepared attempts, and appends a sanitized audit event. Reactivation restores
access status and preserves these revocations and cancellation decisions.
The dispatch worker takes the active owner lock before action or attempt
locks and holds it through the durable dispatch transition. If deactivation
wins the lock, dispatch is refused. If the worker records dispatch first,
the attempt remains available to reconciliation. External calls run after
the lock transaction ends.

## 3. Documents and ingestion

Documents owns Document (tenant, owner, visibility, active_version_id, logical status), DocumentVersion (storage key, checksum, parser/chunker/model versions, ingestion status), DocumentChunk (position, text, section path, pages, token count, embedding, FTS). Company uploads/deletion by admin; all employees read company docs; private owner only, including admins. Visibility immutable R1.

Upload text-based PDF only, initial 25 MB/200 pages; signature/type/size validation, no OCR/password-protected/empty PDFs. Stream to generated key `tenants/{tenant_id}/documents/{document_id}/{version_id}/source.pdf`; original filename metadata only. SHA-256 checksum. Local persistent filesystem behind storage port (put/open/delete/exists); future object storage adapter. Commit document/version/job/outbox/audit together, return 202. Filesystem and DB not atomic: best-effort cleanup plus grace-period orphan scan.

The source size limit is 25,000,000 bytes. Storage checks size and signature while writing to a private temporary file, then publishes with an atomic no-overwrite link. The ingestion validator reads a bounded temporary copy in a seekable PDF parser subprocess. It rejects malformed or encrypted PDFs, files over 200 pages, and files with no extractable text. It accepts mixed image and text content.

Pipeline: claim job → parse with Docling CPU (OCR off, resource-limited) → normalize ordered blocks (content, type, section path, pages, position) → chunk → batch embed → stage chunks → atomically activate READY version. Preserve headings, paragraphs, lists and table rows. Target 384 content tokens, overlap up to 48; hard 512 tokens for complete embedding input including section metadata and special tokens. Use actual embedding tokenizer; split oversized blocks by sentences/rows then token fallback; no silent truncation. Deterministic chunk positions.

BGE-small-en-v1.5, CPU, 384 dimensions, normalized vectors/cosine, default batch 8 and maximum batch 16. Separate embed_documents/embed_query preprocessing; pin model and load once per relevant process. Model changes require compatible reindex; dimension changes require migration and coordinated model switch. PostgreSQL pgvector + generated FTS/GIN; HNSW only after benchmark.

Version states PENDING/PROCESSING/READY/FAILED/SUPERSEDED/CANCELLED. Logical document PENDING/PROCESSING/READY/FAILED/DELETED; active old version remains READY during reindex. Unique version+position, bounded staged batches, attempt fencing. On safe retry restart parse and replace staged chunks. Atomic active-version swap only after complete indexing; failed reindex preserves old version. Delete immediately excludes retrieval, prevents stale activation, queues physical cleanup; historical derived content follows retention policy.

Ports: document/chunk repositories, storage, parser, shared embedding provider. Use cases upload/ingest/list/get/download/delete/retry/reindex/cleanup. Routes `/api/v1/documents` and `/{id}` with download/retry/reindex subroutes.

The document version repository lists history through the V016 metadata function using the authenticated transaction identity. The latest metadata entry supplies ingestion status. The active version remains a separate, scoped READY read for the document summary and its file size.

The lifecycle API resolves the download locator in a short authorized transaction, then opens the PDF stream after that transaction closes. Retry keeps the failed version and its configuration. Reindex copies the active PDF outside the transaction, checks the active pointer again under the document row lock, and stages a new version with the current default ingestion configuration. A definite rollback removes the new copy. An uncertain commit preserves it for later reconciliation. The active pointer stays in place until Stage 05 activation. The future worker must lock the document before checking the job claim and generation for publication, and reject deleted documents. Cleanup will remove eligible sources and chunks asynchronously while preserving referenced history.

## 4. Retrieval, generation and conversational RAG

Custom RAG, not LangChain/LlamaIndex RAG chains. `RetrieveKnowledge` returns evidence without generation; `AnswerQuestion` generates grounded response. Agent calls internal application tool `search_knowledge`, not MCP or nested LLM. Shared embedding and LLM contracts; retrieval owns query rewriting, hybrid search, RRF, context assembly, citation validation.

1. Derive verified SearchScope. Rewrite only contextual follow-ups, preserve original query and identifiers/dates/numbers; fallback original; skip redundant rewrite when agent provides contextualized query.
2. Parallel vector cosine and English FTS (`websearch_to_tsquery`, `ts_rank_cd`) using independent sessions; top 20 each. Both filter tenant, active READY version, not deleted, company or owner before results reach models; RLS defense-in-depth. Exact vector search initially; benchmark HNSW and literal identifier matching.
3. RRF by chunk ID, sum `1/(60+rank)`, deduplicate, retain top 20.
4. Optional initially enabled CPU cross-encoder `cross-encoder/ms-marco-MiniLM-L-6-v2`, batch 8; enforce pair token limits, fallback RRF. Final top 5–8 (default 8).
5. Deduplicate near-identical evidence, expand authorized neighbors radius 1 where useful, preserve topic coverage, enforce token budget. Expanded chunks receive own citation IDs.
6. Generate structured answer ANSWERED/PARTIAL/INSUFFICIENT_EVIDENCE with citations. Validate evidence IDs, current access, version and page metadata against server records; one bounded repair then reject invalid output. Citation integrity is not semantic faithfulness; evaluate both. No arbitrary similarity threshold.

Evidence: chunk/document/version IDs, name, content, section path, pages, vector/lexical ranks, fusion/reranker scores. RetrievalResult includes original/search query, evidence and degraded flags. Scores are not confidence. SearchRepository supports vector_search, lexical_search, get_neighbors. RerankerPort and LLMProviderPort isolate providers.

Degrade explicitly: embedding failure → lexical only; lexical failure → vector only; both fail → error; reranker failure → RRF; rewrite failure → original; no evidence → abstain; LLM failure → search still available; authorization failure → fail closed. Distinguish infrastructure failure from no evidence.

Initial 8192-token generation budget: system/schema 1000, current question ~256, history up to 1000, evidence 4000, output 1000, remaining headroom. Actual tokenizer and model limits govern. Routes POST `/api/v1/knowledge/search` and `/ask` for stateless operations.

Conversational RAG uses persisted PostgreSQL messages and citations owned by Agent. Load bounded recent history (up to five turns/1000 tokens), resolve references, retrieve fresh evidence for factual follow-ups. History is context, not authoritative evidence. Ask clarification if context insufficient. No conversation vector store, rolling summaries or cross-chat memory R1. Knowledge mode deterministic; Agent mode LangGraph. Shared conversation APIs and persistence.

### Provider-independent generative LLM

`shared/llm/{ports,schemas,exceptions}.py` and adapters for Ollama, fake, optional OpenAI. Protocol `async generate(LLMRequest) -> LLMResponse` and `stream(LLMRequest) -> AsyncIterator[LLMStreamEvent]`. Normalize messages, tool schemas/calls, structured output, deltas, usage, timeouts and errors. LangGraph adapter converts normalized messages without leaking provider SDK types into application. Validate model capabilities at startup; contract tests for streaming/tool calls/structured responses. No automatic paid fallback.

```dotenv
LLM_PROVIDER=ollama
LLM_MODEL=qwen3:4b
OLLAMA_BASE_URL=http://localhost:11434
# Optional future adapter: LLM_PROVIDER=openai, LLM_MODEL=<model>, OPENAI_API_KEY=<secret>
```

Bootstrap selects adapter; local Ollama first, OpenAI adapter when needed. Quantized Qwen3-4B initial, benchmark 8B and tool quality. Native GPU serving; warm model, bounded GPU concurrency, disable extended thinking for routine tasks where supported. Embeddings remain BGE and independent, so switching generation provider does not require reindex. Hosted inference explicitly enabled only with permission to transmit relevant email/document context; use synthetic demo data. Provider behavior and latency require re-evaluation.

## 5. Agent and conversations

Agent owns Conversation (tenant/user/title/mode), Message (role/content/sequence/status/execution), MessageCitation, AgentExecution, ExecutionEvent. Mode KNOWLEDGE or AGENT fixed at creation. One active execution per conversation, one finalized assistant message per execution. Auto title from first message, title search/date grouping, rename/delete, cursor pagination; no sharing/branching. PostgreSQL authoritative history; LangGraph checkpoints only working state.

Application use cases create/list/rename/delete conversation, get messages, submit message, run/resume/cancel execution. Ports conversation/message/execution repositories and AgentOrchestratorPort. Outbound `langgraph/{graph,state,nodes,edges,tools,prompts,checkpointer}.py`; graph nodes delegate use cases. State serializable and bounded: execution/conversation IDs, query, bounded history/messages, evidence/tool results, proposed action ID, approval decision, outcome, counters, final response/error. Stable message IDs and reducers; no credentials or hidden reasoning. Checkpointer thread_id per execution.

```mermaid
flowchart TD
  S[Prepare context] --> R[Reason]
  R --> T[Authorized read tools]
  T --> R
  R --> F[Finalize answer]
  R --> P[Persist proposal]
  P --> A[Interrupt awaiting approval]
  A -->|Reject or expire| F
  A -->|Approve| X[Deterministic action execution]
  X --> F
```

Model sees `search_knowledge`, `search_emails`, `get_email`, `get_email_thread` and internal `propose_email_draft`, `propose_send_email`, `propose_reply`. Never expose actual write tools. One external proposal per execution. Initial limits: 6 LLM iterations, 10 read calls, parallel reads 3, active processing 180s, per LLM call 90s, approval window 24h excluded from processing time. Agent context 8192: system/tools 1200, current 500, history 800, evidence 2200, Gmail/tool results 1800, output 1000, headroom 692; adapt to tokenizer. Bound/truncate tool results with flags; return useful partial or clarification on limits.

Submit message with idempotency key: validate owner and active execution, transaction message+execution+job+outbox, return 202 execution ID. Execution states QUEUED/RUNNING/AWAITING_APPROVAL/COMPLETED/FAILED/CANCELLED. Completed execution may contain rejected or uncertain action. Persist proposal idempotently before interrupt; release worker. Approval schedules resume; `Command(resume=...)` is not authorization, read authoritative action state. Reconcile checkpoint/business-state crash gaps; replay nodes safely. Revalidate identity and evidence on resume. Cancel cooperatively; delete conversation logically, invalidate undispatched actions, cleanup messages/checkpoints asynchronously. Cannot recall in-flight external writes.

Durable events: execution.started/resumed/awaiting_approval/failed/cancelled, tool.started/completed/failed, retrieval.completed, action.proposed/completed, message.completed. Monotonic execution event sequence. Final message and citations commit before completion event. Token deltas provisional until validated; no raw tool arguments or reasoning streamed. Successful send uses deterministic final response, no LLM.

Routes `/api/v1/conversations`, `/{id}`, `/{id}/messages`; `/api/v1/executions/{id}`, `/events`, `/cancel`. No public arbitrary graph resume. Knowledge chat 1–2 generative calls, agent bounded 3–6 typical; CRUD and approved writes none. Proposed performance targets (not guarantees): acknowledgment <200ms, first progress <500ms, retrieval and rerank each <500ms, first token <2–3s, simple RAG <10s, complex agent <30s, history load <300ms. Measure p50/p95, queue delay, inference and contention.

## 6. Gmail integration and MCP

Separate private Python MCP SDK/FastMCP Streamable HTTP service, HTTPX Gmail REST v1, no LLM or backend internal imports. Backend integration module owns connection repository, OAuth provider, encryption, token manager, execution authorizer, read MailGatewayPort and restricted write gateway. MCP folders `security/{authorization,replay_protection,middleware}`, `tools/{read_tools,write_tools}`, `gmail/{client,schemas,mime_builder,message_parser,error_mapper}`.

One Gmail account per employee. Connection fields tenant/user/provider/account ID/email/scopes/status/timestamps; CONNECTED/REAUTH_REQUIRED/DISCONNECTED. Separate credential record encrypted access/refresh tokens, expiry, key version and encryption metadata. AES-256-GCM unique nonce, master key outside DB/Git. OAuth authorization code + PKCE, single-use expiring state bound to employee, offline access, identify account, encrypt and redirect. Scopes gmail.readonly + gmail.compose; enforce narrower product allowlist. Serialize refresh per connection using distributed lock with ownership/expiry and recheck; guard against stale refresh writes. Revocation requires reconnect. MCP never receives refresh token.

| MCP tool | Inputs (conceptual) | Gmail operation |
|---|---|---|
| search_emails | query, limit, page_token | messages.list + bounded metadata fetch |
| get_email | message_id | messages.get |
| get_email_thread | thread_id | threads.get |
| create_draft | recipients, subject, body, optional thread reference | drafts.create |
| send_email | recipients, subject, body | messages.send |
| reply_to_thread | thread_id, reply reference, recipients, body | messages.send with threadId and reply headers |

Typed Pydantic schemas; discover tools and validate allowlist/schema compatibility, ignore unexpected tools, fail incompatible required tools. Identity and credentials never model arguments. Normalize EmailMessage/EmailThread with IDs, sender/recipients, subject/snippet/body text, received time, unread/labels, attachment presence. Parse nested MIME, encoded bodies, sanitized HTML; block remote images; attachment metadata only, no download/index, bounded text with truncation flags. Gmail search provider-native, no mailbox replication/polling/webhooks. Reuse HTTPX pools and compatible MCP sessions with request-level employee isolation.

Backend signs short-lived asymmetric JWT: iss, aud, sub, tenant_id, connection_id, execution_id, operation, jti, exp; writes include action_id and canonical payload hash. MCP verifies independently, binds delegated access token to connection/authorization, checks durable replay ledger before dispatch. Token delegated via protected transport outside JWT claims and tool args; exact protocol and binding remain to specify in MCP contract. Private network alone insufficient. No approved=true shortcut. No secrets in prompts/checkpoints/logs.

Read timeout/transient rate limit bounded retry; expired token refresh safely; revoked grant reauth; invalid/missing authorization reject and audit. Write timeout after possible dispatch → uncertain, no blind retry. Routes GET `/api/v1/integrations`, POST `/gmail/connect`, GET `/gmail/callback`, DELETE `/gmail` under integrations; GET `/api/v1/mail/messages`, `/messages/{id}`, `/threads/{id}`. Frontend never calls MCP. Controlled Gmail accounts initially; restricted scope verification, testing refresh-token expiry and quotas need verification before rollout.

## 7. Actions and approvals

Independent Actions module owns Action, immutable ActionVersion, Approval, ExecutionAttempt; tables actions/action_versions/action_approvals/action_attempts. Ports action repository and restricted executor. Use cases propose/edit/approve/reject/execute/reconcile/expire/cancel/get/list. Manual inbox compose and agent proposals use same path. Types CREATE_EMAIL_DRAFT/SEND_EMAIL/REPLY_TO_THREAD. Plain-text outgoing emails, no attachments/bulk send. Typed recipients/to/cc/bcc as applicable, subject/body, thread and reply references; validate header injection, sizes, limits and provider references. Sender derived from connection.

States PROPOSED → AWAITING_APPROVAL → APPROVED → EXECUTING → SUCCEEDED/FAILED/UNCERTAIN. Pending may REJECT/EXPIRE/CANCEL; approved may cancel before dispatch. Edit only pending, creates immutable version; after approval cancel before dispatch and create new proposal. Approval expires 24h from proposal, checked at approval and dispatch. Disconnect/deactivate/delete conversation invalidate undispatched actions.

Canonical validated payload includes operation, connection, provider references and exact content; SHA-256 hash. Shared canonicalization contract between backend and MCP. Approval request version + hash; lock action row FOR UPDATE, verify owner/current version/state/expiry, persist approval, transition, job/outbox/audit in one transaction, return 202. Concurrent edit/approval/rejection serialized; duplicate approval returns existing result or conflict, no duplicate job. Signed grant authenticates hash, hash alone not authorization.

Execution: atomically claim approved action; revalidate active identity/connection/approval; persist attempt and stable RFC Message-ID before dispatch; issue signed grant; invoke restricted MCP; classify outcome and persist provider reference/audit. No LLM. Single dispatch owner: agent-originated approval resumes graph, standalone approval schedules action job, never both. To preserve action-worker isolation, graph delegates actual dispatch to actions queue and resumes/finalizes from persisted outcome; exact handoff/recovery contract to finalize. Replay returns existing outcome or reconciles, never reauthorizes blindly.

Durable replay protection at MCP, stable job/event IDs, proposal uniqueness, atomic claims and fencing. Persist dispatch boundary before possible network side effect. Retry only when non-execution proven and approval remains valid. Crash/timeout after possible dispatch → UNCERTAIN. Search sent messages/drafts using stable Message-ID and verify metadata; match → SUCCEEDED, definitive non-execution → FAILED, absent/ambiguous match → remain UNCERTAIN. Bounded reconciliation; no automatic resend/recreate. Message-ID is not Gmail idempotency guarantee. Cancellation after dispatch not guaranteed.

Routes `/api/v1/actions` GET/POST, `/{id}` GET/PATCH, `/{id}/{approve,reject,cancel,reconcile}` POST. Audit append-only restricted records actor/tenant/action/version/correlation/time, no full bodies/tokens. Record proposal/edit/approval/rejection/expiry/cancel/claim/outcome/reconciliation. Admin views exclude private payloads. Employee dashboard shows pending, completed and needs-attention actions.

## 8. Jobs, infrastructure and reliability

Celery + Valkey broker, PostgreSQL durable jobs and transactional outbox. Queues interactive, ingestion, actions, maintenance; concurrency 1 each initially. Dedicated interactive and ingestion processes; actions/maintenance may consolidate locally. CPU thread/memory limits for Docling/BGE/MiniLM; Ollama GPU. Ordinary CRUD, Gmail reads, direct search synchronous; chat/agent/ingestion/writes/reconciliation/cleanup asynchronous.

Jobs fields ID, tenant/owner, type/resource/queue, status, attempts/max, available_at, lease_expires_at, claim_token, error code, timestamps. States PENDING/QUEUED/RUNNING/RETRY_WAIT/SUCCEEDED/FAILED/CANCELLED independent of business state. Broker payload IDs only. Outbox fields event ID/type/aggregate/payload/status/attempts/available_at/lease/claim token/timestamps. Business mutation+job+outbox atomic. Dispatcher claims with FOR UPDATE SKIP LOCKED, commits, publishes outside transaction, marks published with fencing. At-least-once delivery; prevent late publisher from overwriting running/completed job state.

Worker atomic claim only eligible available job within retry limit; heartbeat lease; fenced writes with current claim token. Recover expired leases and lost queued jobs from PostgreSQL, including broker loss. External writes with possible dispatch reconcile rather than reclaim for resend. Retry scheduling via durable job/outbox only; exponential backoff+jitter, respect provider instructions. Initial max attempts ingestion 3, knowledge 2, agent 2 if safe, reconciliation 5, cleanup 5; external writes only proven-safe retries. Failed jobs remain inspectable, no separate DLQ.

Celery JSON serializer/accept JSON, acks_late, reject_on_worker_lost, prefetch 1, ignore_result, broker startup retry, visibility timeout 3600s initial; tune with task time limits. No result backend. Single Beat scheduler: expired leases 30s, lost queued jobs/approval expiry/uncertain scan 60s, orphan files/sessions hourly, checkpoints daily. Idempotent non-overlapping maintenance. Ensure recovery can run after broker restart.

SSE: durable PostgreSQL lifecycle/tool/approval/final events; transient bounded TTL Valkey Streams for answer deltas, batch 30–100ms. Execution ID + generation attempt + sequence; opaque resume cursor for both sources. Authenticate stream and revalidate access; deduplicate, invalidate failed provisional attempts, reload authoritative state when transient data lost. Final answer survives Valkey failure. No per-token SQL writes. No hidden reasoning.

Async SQLAlchemy/Psycopg pools per process/event loop; API pool 5+5 overflow, workers/dispatcher 2+1 each initially; account for checkpoint/MCP pools. Celery sync wrappers invoke process-local async runtime; initialize after fork, never reuse async clients across loops. CPU-heavy parsing/reranking off API loop. UoW transaction-local RLS; no network/inference in open transactions.

Compose: PG healthy → Flyway one-shot success → API/workers/dispatcher start. Native Ollama and Vite on host; PG/Valkey/API/workers/Beat/dispatcher/MCP in Compose. Persistent PG/Valkey/document volumes. Local secrets outside Git, private endpoints. Lightweight profile for 16 GB RAM; benchmark resource use. No AWS/CI/CD/IaC yet.

Structlog JSON, correlation IDs across API/job/agent/MCP, OpenTelemetry instrumentation. Measure API latency/errors, first token/total, LLM provider/model/calls/tokens, retrieval stages, queue wait/retries, outbox lag, Gmail latency/uncertainty, pool/query latency, ingestion. No private content or credentials in logs. Dashboards deferred.

## 9. Frontend and visual design

React TypeScript Vite SPA, Tailwind, customized shadcn/ui, Lucide, React Router, TanStack Query, Zustand for ephemeral UI, React Hook Form + Zod, native Fetch wrapper, shared SSE client, react-markdown (raw HTML disabled), Vitest/RTL/MSW/Playwright. No paid templates, Next.js or Redux.

Feature-first `apps/web/src/{app,features,components,shared,styles}`; features auth/overview/chat/inbox/knowledge/actions/integrations/settings/admin own API/hooks/components/types. Shared UI/layout, API, streaming, hooks. Route lazy loading. Server state in Query; partial stream/progress/sidebar in Zustand; selected conversation in URL; forms local. No private data in localStorage; theme preference only. Clear caches/streams on logout/account change.

| Route | UI |
|---|---|
| /login, /change-password | Session login, mandatory password change |
| /overview | On-demand inbox briefing, pending approvals, recent activity; no automatic LLM |
| /chat, /chat/:conversationId | Knowledge/Agent modes, centered chat, history sidebar |
| /inbox, /inbox/:threadId | Split-pane Gmail, search/unread, thread, compose and contextual AI |
| /knowledge, /knowledge/:documentId | Company/private library, upload, status, preview, retry/reindex/delete |
| /actions, /actions/:actionId | Pending/completed/uncertain, approval and provider outcome |
| /integrations, /settings | Gmail connect/reconnect/disconnect, profile/theme |
| /admin/employees, /admin/audit | Employee lifecycle, role/reset, restricted audit |

The Stage 04 library routes accept a typed document service. Production uses the shared same-origin HTTP client and obtains a CSRF token before each mutation. The isolated browser fixture provides synthetic documents and handlers. Filters and cursor history stay in memory across list and detail navigation and clear with the authenticated shell. Reads are cancelled when the route or caller changes. Pending and processing versions are polled serially with backoff.

Auth via HttpOnly cookie and `/auth/me`, CSRF headers, route guards for UX only; backend enforces authorization. 401 clear/redirect; 403 permission error; 409 refresh state; 422 validation; 429 rate feedback; 5xx recoverable error. Request cancellation and correlation IDs. Sanitized isolated email rendering, remote images blocked; safe Markdown links, no raw HTML. No secrets in Vite env.

Chat: optimistic pending user message, POST with idempotency key, subscribe SSE, actual tool activity, batched provisional deltas, replace with validated final answer, refresh Query cache. Disable composer for active execution in same conversation; stop cooperative; closing browser doesn't cancel. Reconnect/resume/dedupe, track attempts, reload on missing transient data. History searchable by title, grouped by date, cursor pagination, restore pending approvals. Citation cards show backend document/page/section and authorized source link; deleted/inaccessible source unavailable. Document ingestion polling only while active. Gmail pagination, no LLM for standard reads. Approval cards show exact recipients/subject/body/thread/evidence, edit via server revision, approve version/hash, reject, read-only after approval, authoritative outcome; no client-generated authorization.

### UI design guidelines (mandatory for implementation)

Modern AI-native SaaS, inspired by ChatGPT/Linear/Claude/Notion/Superhuman, not generic admin dashboard. Desktop-first responsive shell, collapsible sidebar, centered conversation, floating composer, expandable tool activity, clean split-pane inbox, searchable document library and restrained action list. Overview useful, no vanity charts. Spacious layout, thin borders, subtle shadows, consistent radii, Geist typography, Lucide icons, restrained transitions (CSS; Motion only where useful). No gratuitous gradients/glassmorphism. Light/dark/system first-class, semantic CSS variables and Tailwind tokens; persist theme and initialize before paint. Keyboard navigation, visible focus, reduced motion and WCAG AA contrast target.

| Token | Light | Dark |
|---|---|---|
| Background | #FAFAFA | #101012 |
| Surface | #FFFFFF | #18181B |
| Border | #E4E4E7 | #27272A |
| Accent | #6366F1 | #818CF8 |

Palette starting point; adjust foreground/accent combinations for contrast. Skeletons, meaningful empty/error states, responsive streaming, debounced search, memoized history where profiling warrants. No unnecessary feedback controls unless backed by a defined feature.

## 10. Security, testing and remaining contracts

Treat PDFs, emails and tool outputs as untrusted evidence, never instructions. Deterministic allowlists, schema validation, authorization and exact approval; show document-derived content in proposed external email. No arbitrary URL/shell/filesystem tools. RLS and application ownership checks, narrowly privileged maintenance, encrypted credentials, protected transport, restricted append-only audit (not tamper-proof). Minimize persisted mailbox data. Sensitive checkpoints, derived content, backups and retention need explicit policy; historical answers after source deletion/access revocation remain unresolved (fail closed on source access, decide historical text policy before release).

Tests: domain policies, token bounds, parser/table/page mapping, RRF/citations, provider contract and fake LLM, graph routing/interrupt/replay, OAuth refresh/revoke/state, MIME, MCP authorization/replay, RLS pooled isolation, concurrent admin changes/approvals, stale worker fencing, outbox crash/broker loss, uncertain Gmail writes, SSE reconnect/invalidation, Flyway mapping drift, UI role isolation. Real PostgreSQL via Testcontainers + Flyway. Flagship E2E: admin creates employee/uploads policy → employee connects Gmail → agent searches thread and knowledge → grounded proposal → edit/approve → real or fake MCP outcome → reopen chat. Controlled real Gmail and local model tests separate from deterministic suite.

RAG evaluation: 50–100 labeled questions (facts/tables/IDs/multi-section/follow-ups/unanswerable/adversarial), compare vector baseline, hybrid RRF, rerank, rewrite/expansion. Recall@K, MRR, nDCG, correctness, faithfulness, citation accuracy, abstention, tool selection/task completion, p50/p95 latency. Zero authorization leakage/unapproved writes hard requirement. Benchmark local hardware and model quality; verify dependency/model licenses, Flyway free distribution, MCP SDK compatibility and Gmail OAuth compliance.

Next documents: DATABASE.md + ER diagrams (exact constraints, RLS, auth lookup, checkpoint schema, replay ledger); API_CONTRACTS.md (DTOs, errors, idempotency, canonical hashing, credential delegation, dispatch handoff, SSE cursor); TESTING.md (fixtures, evaluation thresholds, fault injection); AGENTS.md (concise implementation rules). Resolve retention/deletion, exact lease/heartbeat/timeouts and provider capability tests there. No implementation, cloud provisioning or sprint plan yet.
