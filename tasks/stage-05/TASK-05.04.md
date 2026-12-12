# TASK-05.04 — Structure-aware chunking

## Objective
Convert the normalized document output from TASK-05.03 into deterministic, retrieval-ready chunks. Follow AGENTS.md and existing HLD, LLD and database contracts. Keep production ingestion gated.

## Implementation
- Add a framework-independent chunking application component and tokenizer port; keep tokenizer implementation behind an adapter. Reuse the normalized parser contract. No generic LangChain splitter.
- Use the BGE-small-en-v1.5 tokenizer (same pinned tokenizer and input formatting intended for TASK-05.05). Request approval before adding dependencies, changing the lockfile or provisioning new model artifacts. Use explicitly provisioned local artifacts; no runtime downloads. Fake tokenizer for focused unit tests; verify real tokenizer boundaries separately.
- Target 384 tokens, overlap up to 48 tokens, hard maximum 512 tokens measured on the exact final embedding input including heading metadata and special tokens. Never silently truncate content. Account for long headings with deterministic bounded metadata formatting. Preserve original heading metadata separately.
- Group adjacent compatible blocks in reading order within sections. Prefer paragraph/list/table boundaries; split oversized blocks using tokenizer-aware boundaries with forward progress and no lost source content. Preserve list nesting and table header context where feasible; split oversized rows/cells safely, retain their provenance and avoid inventing cells. Do not carry overlap across unrelated sections. Avoid empty or overlap-only chunks.
- Preserve heading hierarchy, source block references and sorted unique one-based page references from contributing content (including overlap). Unknown provenance stays unknown; never fabricate page numbers. Preserve existing database-compatible metadata contracts and flag any incompatibility before changing schema.
- Produce stable chunk order and indices, content and metadata; identical input/config yields identical output. Bound output and processing work; fail explicitly for invalid configuration or impossible token budgets. No embeddings, database writes, worker registration, migrations or unrelated refactors.

## Automated verification
- Test empty input, short and multi-section documents, exact boundaries, oversized paragraphs/headings, nested lists, tables with repeated headers and oversized cells, overlap, Unicode, unknown/multi-page provenance, deterministic output and forward progress.
- Assert every final embedding input fits 512 tokens with real tokenizer and special tokens; check source coverage and no empty/overlap-only chunks. Verify parser-to-chunker contract with a representative normalized fixture.
- Run focused tests, Linux backend regression, Ruff, formatting, mypy, lock validation and git diff --check. Report skips and reasons. Use disposable verification only; do not start development servers or modify persistent data.

## Manual verification (deferred until final project review)
Document the exact reproducible command to run the focused chunker tests and real-tokenizer fixture verification in README. Expected: stable ordered chunks, meaningful section metadata, correct page references, bounded overlap, no missing source content and all final inputs <=512 tokens. No external inference or runtime downloads.

## Completion
Report changed files, decisions, actual test results, dependencies/model pins and licenses if applicable, limitations and manual verification commands. Stop at READY_FOR_REVIEW or BLOCKED. Do not commit, push or begin the next task.
