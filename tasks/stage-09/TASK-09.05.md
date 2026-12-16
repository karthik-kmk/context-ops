# TASK-09.05 — Gmail integration smoke verification

Follow AGENTS.md and existing API/design contracts. Reuse the Stage 09 implementation and existing 28 passing focused tests; do not repeat them without a relevant change.

## Scope
- Check Gmail OAuth configuration against docs/GMAIL_OAUTH.md and provide only missing operator setup steps (Google Cloud Gmail API, consent/test user, OAuth web client, exact configured redirect URI, local secrets). Never print or commit secrets.
- Operator starts services and performs consent using a controlled account. Verify connection status, inbox listing, one message and thread read, then disconnect and verify subsequent reads are rejected. No Gmail writes. Do not revoke a real connection without operator agreement.
- If credentials or consent are unavailable, report the real smoke as pending; do not substitute fixture results as real verification.
- Fix only evidenced significant integration/security issues. Run focused tests for changed behavior only, plus git diff --check. No new dependencies or migrations without approval.
- Defer full regression and broader manual testing to Stage 15; retain earlier outstanding verification items. No new test suite, benchmark, or lengthy report.

## Completion
Report actual checks, results, remaining blockers and changed files in at most 15 lines. Expected: successful authorized reads, no exposed credentials, disconnected reads rejected. Do not start persistent services, commit, push, or advance to Stage 10. Stop READY_FOR_REVIEW or BLOCKED as appropriate.
