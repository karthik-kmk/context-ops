# TASK-07.01 — LLM abstraction and Ollama adapter

Follow AGENTS.md and the existing HLD, LLD and API contracts. Read only relevant sections and implementation files.

## Scope
- Implement shared LLM port and typed request/response/event/error contracts for async generation and streaming, including structured JSON schema output and normalized tool-call representation as required by the LLD. No agent or tool execution yet.
- Implement Ollama adapter using existing locked HTTP dependencies, reusable async client, configurable model/base URL, bounded concurrency, timeouts, cancellation and lifecycle cleanup. Default local model qwen3:4b; disable extended thinking where supported. Never expose reasoning, secrets or raw provider errors. No automatic hosted fallback or runtime model downloads.
- Provide deterministic fake provider for tests. Keep provider-specific types out of application contracts; no OpenAI adapter yet.
- Document explicit local model provisioning and native Windows Ollama connectivity from Docker. Verify model license, exact tag/digest, quantization and download size; request approval before downloading any new artifacts or dependencies. Do not assume GPU availability.
- No prompt pipeline, knowledge ask API, database changes or frontend changes in this task.

## Verification
- Focused automated tests for request mapping, structured output, streaming including fragmented events, tool-call normalization, malformed responses, timeout, cancellation, concurrency and cleanup. Use mocked transport for failure cases.
- Real local Ollama smoke if approved and available: structured response and streaming; report model identity, cold/warm latency and resource usage where measurable. If unavailable, report explicitly; do not claim real inference passed. No persistent application data changes or development server startup; disposable test harness allowed and cleaned up.
- Run lint/type checks for affected code. Full regression at stage completion.

## Manual verification (deferred)
Document minimal commands to provision/start Ollama and exercise the adapter, expected valid structured response and streamed text. Never download models automatically.

## Stop
No commit, push or next task. Report READY_FOR_REVIEW or BLOCKED, changed files, tests actually run, measurements and limitations in at most 15–20 lines unless a blocker requires detail. Avoid redundant documentation.
