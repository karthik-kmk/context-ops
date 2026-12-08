# TASK-04.02 — File Storage and PDF Validation

## Objective
Implement the document storage port, local filesystem adapter and PDF validation required for Stage 04. Follow AGENTS.md and the canonical BRD, HLD, LLD, DATABASE and API_CONTRACTS documents. Inspect the existing document module before implementation.

## Scope
- Define the storage port using the canonical async put/open/delete/exists contract. Keep filesystem details outside the domain and application layers.
- Implement local storage with a configurable root outside the source tree, suitable for a persistent Compose volume. Use generated tenant/document/version UUID keys following the documented source.pdf layout. Never use an uploaded filename as a storage path.
- Stream bounded input and calculate SHA-256 and byte count without loading entire files into memory. Enforce the documented 25 MB limit (use the canonical byte definition consistently). Reject empty input, invalid PDF signatures, malformed PDFs, encrypted/password-protected PDFs and PDFs exceeding 200 pages. Reject clearly unsupported image-only/no-text PDFs consistent with the documented no-OCR scope; do not implement full ingestion or reject mixed-content PDFs merely for containing images.
- Use a maintained, openly licensed PDF library if needed; inspect existing dependencies first and obtain approval for new major dependencies per AGENTS.md. Keep blocking filesystem/PDF work off the async event loop. Bound parsing resources and document residual parser risks; do not claim complete malicious-PDF detection.
- Prevent absolute paths, traversal, symlink escapes and accidental overwrites. Use exclusively created temporary files and atomic no-clobber publication; clean partial files on errors and cancellation. Ensure concurrent writes cannot overwrite an existing source. Define safe missing-object behavior and idempotent deletion. Do not expose absolute paths or sensitive document contents in errors/logs.
- Wire configuration and Compose storage volume as needed, following existing settings conventions. Document operator setup, persistence and permissions. Do not alter existing persistent database or storage contents.

## Boundaries
No HTTP endpoints, document/job/outbox orchestration, PDF ingestion pipeline, OCR, chunking, embeddings, S3 implementation or frontend changes. No migrations expected. Do not silently change canonical contracts; report conflicts and request approval where required. Storage/DB coordination and orphan recovery belong to later tasks.

## Automated verification
Use isolated temporary storage and synthetic PDF fixtures. Cover valid PDF round trip, checksum and byte count, exact size/page boundaries, malformed/encrypted/empty/image-only files, mixed content, missing objects, traversal/absolute paths/symlink escapes, duplicate and concurrent writes, interrupted streams, cancellation and cleanup. Exercise the actual local adapter, not only mocks. Verify configuration and Compose rendering, run relevant backend regression tests, Ruff, mypy and lock checks as applicable. Report actual results and skips. Do not start development servers; the developer operates them. Follow AGENTS.md for disposable automated test infrastructure.

## Manual verification (developer)
Provide exact runnable commands from the repository root in the implementation report for the following checks:
1. Run the focused storage/PDF tests. Expected: valid synthetic PDF is stored/read/deleted, byte count and checksum match, invalid inputs are rejected and no partial files remain.
2. Run the backend regression suite using the existing disposable harness where database tests are needed. Expected: all applicable tests pass; persistent database untouched.
3. Validate Compose configuration and inspect storage root/volume settings without printing secrets. Expected: storage is persistent, writable by the intended runtime user, and not publicly served.
4. Inspect git diff and status. Expected: changes limited to this task, no generated PDFs, credentials or local storage data tracked.

## Completion
Report implementation, files, execution flow, decisions, dependency/configuration changes, actual test results, manual commands and expected behavior, and blockers. Stop at TASK-04.02. Do not commit, push, start development servers or proceed to the next task.
