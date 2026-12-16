# TASK-10.03 — Final MCP integration

Follow AGENTS.md and canonical design/API documents. Close Stage 10 without expanding scope.

## Tasks
- Inspect existing Compose, bootstrap, shared Gmail package and MCP client/server wiring for integration inconsistencies. Confirm private unpublished listener, Gmail egress, authenticated discovery, execution-scoped grants, token fingerprint binding, replay protection and strict read-tool allowlist. Preserve public inbox behavior.
- Fix only concrete blocking integration/security defects. No new tools, agent orchestration, writes, dependencies or migrations without approval. Do not start development servers.
- Reuse successful TASK-10.01/10.02 verification results. Run git diff --check; only run targeted checks for changed behavior. No repeated builds, database suites or full regression if unchanged.
- Record unresolved verification concisely in existing operator documentation if not already recorded: real Google OAuth/read smoke, production TLS, full regression and prior verification debt. Do not claim these passed.

## Manual verification (deferred to Stage 15)
With operator-configured Google OAuth and private MCP service, connect controlled account, execute authorized read tools and confirm normalized results; reject invalid/replayed grants and disconnected access. No Gmail writes.

## Completion
Report READY_FOR_REVIEW or BLOCKED, concrete changes, actual checks and remaining limitations in at most 15 lines. No commit, push or next task. Clean up any disposable resources. No redundant progress files.
