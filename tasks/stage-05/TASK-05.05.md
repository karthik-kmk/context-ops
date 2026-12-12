# TASK-05.05 — Local embedding generation

## Objective
Implement the local BGE-small-en-v1.5 embedding adapter behind an application port. Follow AGENTS.md and the existing HLD, LLD, database design and TASK-05.04 chunk contract. Keep production ingestion gated until TASK-05.06.

## Implementation
- Define an EmbeddingPort with document batch and query embedding operations, typed failures and explicit model identity. Keep model libraries outside domain/application contracts.
- Use BAAI/bge-small-en-v1.5 at the existing tokenizer revision `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a`. Verify model/tokenizer compatibility, license, exact artifact hashes and pooling configuration. Request approval before provisioning new model artifacts or changing dependencies/lockfile. Reuse approved CPU PyTorch and tokenizer dependencies where practical; justify any new dependency.
- Explicitly provision pinned local model artifacts; runtime must work offline with read-only model files, no remote code execution, no automatic downloads or paid APIs. Prefer safetensors. Keep weights out of Git and ordinary API image/runtime where practical.
- Consume TASK-05.04 exact embedding strings without adding another document prefix. For query embeddings use the model-recommended retrieval instruction; verify it against the pinned model documentation. Use model-correct CLS pooling and L2 normalization. Return ordered finite 384-dimensional vectors; reject invalid dimensions, zero norms and non-finite values.
- Validate exact token counts including special tokens and query instruction; reject inputs exceeding 512 tokens rather than silently truncating. Define empty input behavior explicitly. Batch with a conservative configurable size (initially 8), bounded CPU threads (initially 2), padding and attention masks. Use eval/inference mode.
- Load lazily once per worker child, never before fork. Bound inference concurrency and avoid blocking the async event loop; document cancellation and timeout semantics honestly (do not claim thread cancellation stops native inference). No DB transaction during inference. Ensure cleanup and typed errors for missing/corrupt artifacts and inference failures. Expose model revision/config identity for later version metadata. No persistence, retrieval API, worker handler activation or unrelated refactoring.

## Automated verification
- Unit tests using fakes for ordering, batching, empty/invalid input, 512/513 boundaries, query instruction, dimension/norm/finite checks, error mapping and model reuse.
- Real offline Linux smoke test with pinned checksum-verified artifacts and disabled networking: verify 384 dimensions, unit norms within tolerance, stable order, batch versus single consistency within numerical tolerance, and a simple relevant-versus-unrelated similarity assertion. Test actual TASK-05.04 embedding strings including Unicode. Record cold load, warm batch latency, batch size, peak memory and CPU configuration; do not generalize fixture results to production throughput.
- Run existing Linux backend regression, Ruff lint/format, mypy, lock validation, Compose validation if changed, and git diff --check. Report actual passes/skips and reasons. Clean disposable resources; preserve approved local model artifacts. Do not start persistent development servers or touch persistent database/storage.

## Manual verification (deferred until final review)
Document exact provisioning/checksum and offline smoke commands in README. Expected: no network access at runtime, ordered finite 384-dimensional unit vectors, over-limit inputs rejected, relevant fixture scores higher than unrelated fixture, repeated calls reuse model. Record observed resource usage and limitations. No database changes expected.

## Completion
Report files, decisions, dependency/model approvals, actual tests and limitations. Stop at READY_FOR_REVIEW (or BLOCKED with exact reason). Do not commit, push or proceed to TASK-05.06.
