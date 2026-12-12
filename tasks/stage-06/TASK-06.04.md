# TASK-06.04 — Local cross-encoder reranking

Follow AGENTS.md and canonical BRD/HLD/LLD/API documents. Build on TASK-06.03; implement only this task.

## Requirements
- Add a typed reranking port and local adapter for `cross-encoder/ms-marco-MiniLM-L-6-v2`. Keep model-specific code outside the retrieval application layer.
- Before downloading anything, report exact pinned revision, artifact filenames/sizes, license evidence, checksum/provisioning plan and any dependency changes; wait for approval. Prefer existing locked CPU torch/transformers/tokenizer dependencies and safetensors. No remote code, paid APIs or runtime downloads. Verify artifacts before loading; document offline provisioning and read-only mounting.
- Rerank at most 20 fused candidates using the original query and bounded query/chunk pairs (include useful heading context). Respect the actual model/tokenizer pair limit, including special tokens; explicitly document deterministic truncation and preserve original evidence text. Do not silently truncate the query. Use correct model-specific scoring semantics; scores are relevance signals, not calibrated probabilities.
- Default batch size 8, two CPU threads, configurable within safe bounds. Reuse a process-local model, evaluation/inference mode, bounded off-event-loop execution and concurrency. Validate score count, order and finiteness. Deterministic ties preserve RRF order then chunk ID. Preserve original branch ranks/scores and fusion metadata; expose reranked status and score separately.
- Integrate optional reranking after RRF, preserving retrieval mode and warnings. On classified model availability failure or bounded timeout, return RRF order with typed warning; propagate authorization, integrity and unexpected errors. Cancellation must propagate; native work retains its concurrency slot until finished. No database transaction held during inference. Revalidate candidate identities, authorization and active READY versions after inference or fallback, including access revocation/deletion/reindex races. Never pass unauthorized candidates to inference. Keep final evidence assembly/top-k budgeting for 06.05.
- Document configurable timeout (initial ceiling 5 seconds for warm reranking, subject to measurement), explicit warm-up path and cold-load behavior; API lifecycle wiring belongs to 06.06. Keep total retrieval deadlines bounded. No schema changes or unrelated refactors.

## Automated acceptance
- Unit tests: pair construction/token boundaries, batch order, deterministic ties, metadata preservation, empty inputs, candidate cap, invalid/nonfinite scores, model reuse, fallback classification, cancellation and bounded concurrency.
- Disposable PostgreSQL tests: authorization before inference and fresh revalidation after inference/fallback; deleted, superseded, private and cross-tenant evidence excluded; revocation during reranking fails closed or excludes stale evidence according to existing contracts.
- Real pinned model offline Linux smoke with networking disabled: relevant pair outranks unrelated pair, batch/single consistency within tolerance, long pair handling, model reuse and checksum failure. Include a small labeled comparison of RRF versus reranked order; report actual results even if reranking does not improve them. Measure cold load, warm latency for up to 20 pairs and peak memory; no claims of enterprise-scale performance.
- Run focused and full backend regression, Linux mypy, Ruff lint/format, offline lock validation, Compose config and git diff --check. Report skips and separately executed suites. Use disposable harness only; clean up resources and preserve approved artifact caches. Do not consume persistent jobs or start development servers.

## Manual verification (deferred)
Document exact provisioning and offline verification commands in README. Expected: finite ordered relevance scores, preserved RRF metadata, authorized evidence only, typed RRF fallback when model unavailable. Do not mark operator checks passed.

## Completion
Report files, flow, decisions, artifact/license details, tests, measured timings/memory, limitations and blockers. Stop at READY_FOR_REVIEW or BLOCKED. Do not commit, push or begin 06.05.
