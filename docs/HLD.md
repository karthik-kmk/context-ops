# ContextOps — High-Level Design

**Version:** 1.1 | **Release:** R1 | **Status:** Architecture agreed; implementation pending

## 1. Purpose and scope

ContextOps is an enterprise knowledge and email assistant. Employees search company and private documents, inspect and summarize Gmail messages, and compose knowledge-grounded email replies. External writes require explicit employee approval. Admins manage employees and company knowledge, but cannot inspect other employees' private resources.

R1 supports one company (tenant), multiple employees, admin/employee roles, text-based PDFs and Gmail. The desktop-first web UI provides overview/on-demand inbox briefing, inbox, AI chat, knowledge base, actions, integrations and settings. Standalone knowledge Q&A is supported.

Out of scope: Outlook, multi-tenant onboarding, OCR, mobile, advanced document ACLs, scheduled agents, multi-agent orchestration, mailbox archive/delete/label operations, SSO and MFA. AWS, CI/CD and production monitoring infrastructure are deferred until the product works locally.

## 2. Architecture

Use a feature-first hexagonal modular monolith with separate runtime processes for API, background workers and outbox dispatch. A custom Gmail MCP server is a separate private service. Model serving is independent of the application. All application dependencies and model weights must have suitable open licenses; no mandatory paid AI APIs or subscriptions. Gmail is an intentional proprietary external-service exception.

```mermaid
flowchart TD
    UI[React web UI] -->|REST and SSE| API[FastAPI]
    API --> DB[(PostgreSQL + pgvector)]
    API --> FS[Document storage]
    API --> MCP[Gmail MCP server]
    API --> RAG[Custom retrieval module]
    DB --> OUT[Outbox dispatcher]
    OUT --> Q[Valkey broker]
    Q --> W[Celery workers]
    W --> DB
    W --> FS
    W --> ING[Document ingestion]
    ING --> DB
    W --> AG[LangGraph agent]
    AG --> RAG
    RAG --> DB
    AG --> LLM[LLMProviderPort]
    LLM --> O[Ollama / Qwen default]
    LLM -.-> C[Optional hosted adapter]
    AG --> POL[Action and authorization policies]
    POL -->|Authorized MCP calls| MCP
    MCP --> G[Gmail API]
```

API and workers share the backend codebase; RAG, ingestion and agent boxes are logical modules, not separate services. API inbox reads also pass integration authorization. Embedding and reranking models run within backend/worker processes initially. The MCP server is never publicly exposed.

### 2.1 Module boundaries

| Module | Owns |
|---|---|
| Identity | Employees, tenant, sessions, roles, authorization context |
| Documents | Upload, visibility, versions, ingestion lifecycle, deletion |
| Retrieval | Chunking/retrieval policies, hybrid search, reranking, evidence and citations |
| Agent | Conversations, executions, LangGraph orchestration, progress events |
| Integrations | Gmail OAuth lifecycle, credential delegation, MCP client and tool registry |
| Actions | Proposals, approval versions, execution claims, outcomes and reconciliation |
| Audit | Security and business audit events with restricted views |

Each feature uses domain, application and adapter layers where meaningful. Domain/application code must not depend on FastAPI, Celery, LangGraph, ORM or provider SDKs. Adapters implement ports; composition root wires dependencies through constructor injection. Graph nodes invoke application use cases. Avoid generic repositories and unnecessary abstractions. Shared infrastructure covers configuration, database, security and observability.

## 3. Technology stack

| Area | Selection |
|---|---|
| Web | React, TypeScript, Vite, Tailwind, shadcn/ui, TanStack Query, React Router; Zustand where needed; React Hook Form + Zod |
| Backend | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2, Psycopg 3, Flyway |
| AI | Ollama, quantized Qwen3-4B initially; benchmark 8B; LangGraph and PostgreSQL checkpointer; LangChain Core only as needed |
| Retrieval | Docling, Sentence Transformers, BGE-small-en-v1.5, MiniLM cross-encoder candidate, pgvector, PostgreSQL FTS, custom RRF |
| Integration | Official Python MCP SDK / FastMCP, Streamable HTTP, Google Gmail API |
| Jobs | Celery, Valkey, PostgreSQL transactional outbox |
| Storage | PostgreSQL and persistent local filesystem behind storage port |
| Security | argon2-cffi, cryptography, PyJWT, Authlib/Google Auth libraries |
| Development | uv, npm, Ruff, mypy, ESLint, Docker Compose |
| Testing | pytest, HTTPX, Testcontainers, Vitest, Playwright, custom AI evaluations |
| Observability | Structured JSON logs (structlog), correlation IDs, OpenTelemetry instrumentation |

Pin compatible versions and verify exact licenses at initialization. Model choices are starting candidates, not measured quality guarantees. No Kafka, Kubernetes, separate vector database, LangSmith subscription or managed agent platform in R1.

Generative inference uses a shared LLMProviderPort (generate and stream), with Ollama default, fake adapter for tests and optional OpenAI adapter later. Configuration selects provider/model; no automatic paid fallback. Embeddings remain independent. Hosted inference requires explicit enablement and permission to transmit relevant data.

## 4. RAG design

### 4.1 Ingestion

```mermaid
flowchart LR
    A[Validate and store PDF] --> B[Persist document + outbox]
    B --> C[Async parse with Docling]
    C --> D[Structure-aware chunks]
    D --> E[Batch local embeddings]
    E --> F[Persist chunks + FTS]
    F --> G[Activate READY version]
```

Validate file signature, size, ownership and visibility. Preserve headings, page references, section paths, tables where supported, and document version. Use structure-aware token-bounded chunks: initial target 384 content tokens, overlap up to 48, hard maximum 512 for complete embedding input including section metadata and special tokens. Include section context in embedding input. Record parser, chunking and embedding versions. BGE-small-en-v1.5 produces 384-dimensional vectors; changing model/dimension requires compatible reindexing. Use GIN for FTS; introduce HNSW only when benchmarks justify it.

Initial upload limits are 25 MB and 200 pages. Reindex stages a new version and atomically swaps the active version; failed reindex preserves the old searchable version. Ingestion is idempotent per document version; unique chunk positions prevent duplicates. Publish a version as READY only after complete indexing. Deleted documents are immediately excluded from retrieval, with asynchronous physical cleanup. Handle orphaned uploaded files if database persistence fails. Reject unsupported scanned PDFs rather than silently indexing empty content.

### 4.2 Retrieval and generation

1. Derive authenticated tenant/user scope; conditionally rewrite follow-up queries while preserving original intent.
2. Run vector and lexical retrieval with identical authorization and READY-version predicates; initial top 20 each.
3. Fuse with reciprocal rank fusion (initial k=60); retain top 20 candidates.
4. Optionally rerank with `cross-encoder/ms-marco-MiniLM-L-6-v2` if evaluation demonstrates benefit; select approximately 5–8 passages.
5. Deduplicate, optionally expand authorized neighboring chunks, and enforce context token budget.
6. Generate a grounded answer or return evidence to the agent. Validate citation IDs against retrieved evidence; abstain or qualify answers when evidence is insufficient.

Evidence contains document/version/chunk IDs, page references, section and text. Citation ID validation does not establish factual entailment; evaluate claim support separately. Retrieval is an internal application use case, not another MCP server or nested agent. Embedding, parsing, storage, retrieval, reranking and LLM integrations use meaningful ports. Parameters are configurable and subject to evaluation.

## 5. Agent orchestration

Use LangGraph for stateful execution, conditional routing, checkpoints and human interrupts. Qwen handles reasoning and composition; deterministic application policies control authorization, writes, limits and state transitions.

```mermaid
flowchart TD
    A[Authenticated request] --> B[Reason / select next step]
    B --> C[Authorized Gmail read or knowledge retrieval]
    C --> B
    B --> D[Grounded answer or clarification]
    B --> E[Persist action proposal]
    E --> F[Checkpoint and interrupt]
    F -->|Reject| G[Cancel action]
    F -->|Edit| E
    F -->|Approve exact version| H[Resume via background job]
    H --> I[Revalidate and claim action]
    I --> J[Restricted MCP write]
    J --> K[Persist outcome and report]
```

Expose only approved read tools and internal knowledge retrieval to model reasoning. The model may propose writes but cannot execute them. Enforce bounded tool calls, execution time and context budget; return clarification or safe failure when necessary. Persist checkpoints in PostgreSQL, scoped to authorized executions. Interrupts release workers; approval resumes asynchronously. Graph replay must not duplicate proposals or side effects. Revalidate access on resume; discard or regenerate stale evidence/proposals when permissions change. Stream meaningful progress and provisional answer tokens, not hidden reasoning. Persist conversations, messages and citations in PostgreSQL; knowledge mode uses deterministic conversational RAG, agent mode uses LangGraph.

## 6. Gmail MCP integration

The backend is the MCP host and owns OAuth connections. Use the official Python SDK and a private Streamable HTTP MCP server. Discover tools via protocol but enforce explicit allowlists and schema validation. R1 tools:

| Tool | Access |
|---|---|
| search_emails | Authorized read |
| get_email | Authorized read |
| get_email_thread | Authorized read |
| create_draft | Exact-payload approval required |
| send_email | Exact-payload approval required |
| reply_to_thread | Exact-payload approval required |

Each employee connects one Gmail account through OAuth authorization code flow with PKCE and single-use state validation. Proposed scopes: `gmail.readonly`, `gmail.compose`. Backend encrypts tokens, refreshes them and handles revocation/reconnection. Delegate only short-lived access tokens via protected transport outside model-controlled arguments. Never expose refresh tokens to MCP or credentials to prompts/checkpoints.

MCP independently validates short-lived signed execution authorization (issuer, audience, subject, tenant, connection, execution, operation, expiry, unique token ID). Writes additionally bind action ID and canonical approved payload hash, with durable replay protection. Credential binding and delegation protocol must be specified in LLD. Gmail results are structured, bounded and treated as untrusted data. Future providers use integration adapters; no plugin marketplace.

### Flagship workflow

Employee asks to reply to a partner using company documentation. Agent searches Gmail, retrieves the thread, retrieves authorized knowledge, composes a cited proposal and pauses. UI displays recipient, subject, body, target thread and supporting evidence. Employee edits/rejects/approves. Approval binds the exact action version. Backend resumes, revalidates permissions, claims the action, calls MCP and persists provider result. UI reports confirmed success, failure or uncertain outcome; never claim success without confirmation.

## 7. Background processing and reliability

Use Celery with Valkey as broker. PostgreSQL is authoritative for jobs, document state, executions, approvals and outcomes. Short reads and state updates are synchronous; ingestion, agent runs, approved writes, reconciliation and cleanup are asynchronous.

Critical state changes and outbox events commit in one PostgreSQL transaction. Dispatcher polls with row locking (`FOR UPDATE SKIP LOCKED`), publishes tasks and records publication. Duplicate delivery is expected; workers use persisted IDs, atomic claims, unique constraints and replay-safe handlers. Recovery scans stale/pending jobs and republishes lost work, including after broker data loss. Use bounded exponential backoff with jitter for transient safe failures; permanent failures require correction. Failed jobs remain inspectable in PostgreSQL.

Logical queues: ingestion, interactive, actions, maintenance. Dedicated interactive and ingestion workers isolate workloads; bound CPU and memory contention. Start with low concurrency (one per workload at most, consolidated workers as memory permits); serialize competing action attempts and allow one active execution per conversation. Configure acknowledgement, visibility timeout, leases, recovery and retry limits in LLD. Do not assume broker or checkpointing alone guarantees delivery or exactly-once execution.

### 7.1 Lifecycle states

| Entity | Main transitions |
|---|---|
| Document | PENDING → PROCESSING → READY or FAILED; FAILED → PENDING on retry; active states → DELETED |
| Agent execution | QUEUED → RUNNING → COMPLETED / FAILED / AWAITING_APPROVAL; approval resumes through QUEUED; rejection may complete with rejected outcome; cancellation → CANCELLED where safe |
| Email action | PROPOSED → AWAITING_APPROVAL → APPROVED or REJECTED; APPROVED → EXECUTING → SUCCEEDED / FAILED / UNCERTAIN; EXPIRED/CANCELLED before dispatch |

Edits invalidate approval and create a new proposal version. Uncertain actions undergo reconciliation; unresolved outcomes remain uncertain. Approval expires after 24 hours; cancellation only guaranteed before dispatch. See LLD for exact-version approval and recovery rules.

### 7.2 External write safety

Persist exact approved payload and execution attempt before contacting Gmail. Atomically claim action; generate stable RFC Message-ID for outgoing messages where supported. On confirmed success record provider identifiers; retry confirmed non-execution only when safe. Timeout/crash after dispatch may mean the write succeeded: mark UNCERTAIN and reconcile using provider evidence (e.g. sent-message search or draft lookup). Absence of a match is not proof of failure. Never blindly resend or recreate a draft after ambiguous failure. Exactly-once Gmail delivery cannot be guaranteed.

### 7.3 Frontend progress

REST starts executions and returns IDs. Persist ordered execution events in PostgreSQL; SSE streams authorized progress and provisional answer deltas via bounded expiring Valkey Streams, with a resume cursor covering durable and transient events. Final validated answers are persisted in PostgreSQL and replace provisional text. UI can recover current status through REST. Events include tool started/completed, retrieval completed, proposal created, awaiting approval and terminal outcome. Do not expose credentials or raw model reasoning.

The React SPA uses a modern AI-native design: Geist typography, restrained indigo accent, semantic theme tokens, light/dark/system modes, collapsible conversation history, centered streaming chat, citations, split-pane inbox and exact-payload approval cards. Avoid generic admin dashboard styling.

## 8. Security and privacy

- Employee authentication: email/password, Argon2id, opaque random session tokens hashed at rest in PostgreSQL, HttpOnly/Secure/SameSite cookies, expiration/revocation, CSRF and origin validation, rate limits via Valkey. Local HTTP development requires an explicit development-only cookie configuration.
- Authorization: RBAC plus ownership. Tenant-aware schema from day one; private resources carry owner identity. Company documents are shared; admin cannot read others' private documents, emails or conversations. Derive identity server-side.
- PostgreSQL RLS provides defense-in-depth. Use non-bypass application roles and transaction-scoped identity for pooled connections and workers; define narrowly privileged maintenance paths. Both retrieval branches enforce identical authorization before content reaches models or rerankers.
- OAuth credentials: AES-256-GCM authenticated encryption with unique nonces; master key outside Git/database. Credential encryption port allows future key management adapters. Internal MCP authorization uses asymmetric JWT signatures, exact operation/payload binding and replay protection. Protect service traffic; TLS required in deployed environments.
- Approval: validate active employee, ownership, connection, exact version/hash, expiry and execution claim. Any execution-relevant change requires fresh approval. The LLM cannot grant privileges.
- Treat email, PDFs and tool outputs as untrusted data. Separate instructions from evidence, validate schemas, bound tool access and require human approval. Show document-derived content in outgoing proposals. Prompt injection and disclosure cannot be eliminated solely through prompts or approval.
- Validate uploads; isolate and resource-limit PDF parsing. Sanitize email HTML, block remote images by default, use parameterized SQL and explicit CORS. No arbitrary URL fetching, shell or unrestricted filesystem tools.
- Audit administrative changes, auth events, document lifecycle, integration changes, tool authorization and action outcomes. Append-only application audit records with restricted database permissions; no claim of tamper-proof storage. Admin views exclude private content.
- Do not replicate entire mailboxes. Persist only necessary workflow content. Treat checkpoints, chunks, conversations and backups as sensitive; retention/deletion must cover derived data. Redact tokens, email bodies and document text from operational logs.

## 9. Local deployment and repository

```text
contextops/
  apps/
    web/
    backend/        # API, worker, dispatcher; feature-first modules
    gmail-mcp/
  database/migrations/  # Flyway SQL, exclusive schema owner
  infra/docker/
  tests/e2e/
  tests/evaluations/
  docs/             # BRD, HLD, LLD, DATABASE, API_CONTRACTS, TESTING
  scripts/
  compose.yaml
  .env.example
  AGENTS.md
  README.md
```

Run PostgreSQL/pgvector, Valkey, API, Celery worker, dispatcher and MCP using Docker Compose; Vite and native GPU-enabled Ollama may run on host. Use persistent database and document volumes. Restrict internal service access; configure secrets outside repository. Native Ollama endpoint must be reachable only by authorized local application processes. Nginx optional locally. Flyway must complete successfully before API/workers start; SQLAlchemy is CRUD only, including in tests. Use health checks and migrations; keep resource usage bounded.

Development machine: Ryzen 7, 16 GB RAM, RTX 3060 (VRAM unconfirmed). Start with quantized Qwen3-4B on GPU, embeddings/reranking on CPU, benchmark 8B and peak memory. Avoid optional monitoring services by default. Future AWS deployment is supported through configurable endpoints and storage/encryption ports, but no AWS provisioning, CI/CD, IaC or production dashboards are part of current build scope.

## 10. Testing and acceptance

| Area | Required coverage |
|---|---|
| Unit | Domain policies, state transitions, chunking, RRF, approval binding |
| Integration | Real PostgreSQL/pgvector, RLS, outbox, idempotency, recovery |
| API/MCP contracts | Authentication, ownership, schemas, token validation, replay protection |
| E2E | Upload → search; Gmail connect/read; grounded reply → approval → provider outcome |
| Failure tests | Duplicate jobs, worker crash, broker loss, stale approvals, ambiguous Gmail writes |
| Security | Cross-user/tenant access, malicious emails/PDFs, credential leakage, unauthorized writes |
| AI evaluation | Retrieval Recall@K, MRR/nDCG, correctness, faithfulness, citation accuracy, abstention, latency, tool selection and task completion |

Build 50–100 representative knowledge questions with labeled evidence; compare vector baseline, hybrid RRF and reranking, then conditional rewrite/expansion. Use deterministic assertions and human-labeled scenarios rather than relying exclusively on LLM judges. Authorization leakage and unapproved writes are hard failures. Fake LLM/Gmail adapters support repeatable tests; use synthetic documents and controlled Gmail test accounts for real integration checks. Performance and quality targets follow measured baselines.

R1 acceptance: authorized employees can ingest and search documents with citations, connect Gmail and read/summarize threads, generate a grounded reply, approve its exact content and execute a real Gmail write with auditable outcome. Unauthorized access and writes are rejected; interrupted workflows recover safely.

## 11. Remaining design and validation

All seven architectural and nine low-level design decisions are agreed. This HLD is not an implementation specification or evidence that the system has been built. Companion LLD.md v1.0 is complete. Next documents: database schema/ER diagram, API and MCP contracts, testing/evaluation plan, and concise AGENTS.md for Codex.

Resolve in those documents: exact schema and RLS policies; API/event contracts; canonical action hashing and durable replay ledger; OAuth credential delegation; checkpoint/business-state consistency; exact lease/heartbeat settings and dispatch handoff; retention and historical-answer policy. LLD records initial session/approval lifetimes, upload limits, model budgets and worker settings. Validate model quality, hardware/VRAM, dependency compatibility and licenses. Google OAuth restricted-scope verification and testing-mode refresh-token expiry may limit public rollout; controlled testing is the initial target. AWS costs and deployment design are deferred.
