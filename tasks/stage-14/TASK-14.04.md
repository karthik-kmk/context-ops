# TASK-14.04 — Dashboard, design consistency and UX polish

Follow AGENTS.md and canonical BRD/HLD/LLD/API documents. Preserve completed Stage 14 features and unrelated changes.

## Scope
- Replace placeholder overview with a polished AI workspace: quick links to chat, inbox, knowledge and actions; show real authorized summaries only where existing APIs support them. Do not invent counts or fetch entire collections for metrics.
- Review navigation, sidebar, page hierarchy, typography, spacing, icons, buttons, forms, status indicators and shared theme tokens across chat, inbox, integrations, actions, knowledge, settings and admin screens. Prefer small shared improvements over rewrites.
- Ensure light/dark/system themes, responsive desktop layouts, keyboard navigation, visible focus, accessible labels, reduced motion and readable contrast. Preserve safe plain-text email and Markdown rendering.
- Improve loading, empty, error and disconnected states. Remove misleading placeholders; explicitly identify unavailable features. Keep approval and uncertain outcome protections unchanged.
- Preserve session isolation, authorization, request cancellation, idempotency and SSE behavior. No private browser persistence. Avoid unnecessary polling or background Gmail requests.

## Constraints
Frontend only; existing dependencies and API contracts. No migrations, backend changes, live Gmail/model calls or development servers. Keep ACTIONS_ENABLED unchanged. No unrelated refactors or new features. Ask before expanding scope.

## Verification
Add focused tests for overview navigation, authorized real data/empty/error states and any changed shared behavior. Run focused affected tests, lint, typecheck, build and git diff --check. No full regression; reuse earlier results where applicable.

## Manual verification (deferred to Stage 15)
Open overview and each existing route in both themes; check responsive navigation, keyboard focus, loading/error states and account switching. Expect coherent layout, no fabricated metrics, no private content leakage and unchanged chat/inbox/approval workflows. Do not claim manual checks passed.

## Completion
Report changes, actual checks/results, limitations and READY_FOR_REVIEW or BLOCKED in 15–20 lines. Stop without commit, push or next task.
