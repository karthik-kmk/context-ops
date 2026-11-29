# TASK-01.03 — Frontend application skeleton

## Objective
Establish a runnable React/TypeScript frontend in `apps/web`, with a minimal modern AI-native shell and theme foundation. Do not integrate backend APIs yet.

## Prerequisites and references
- TASK-01.01 and TASK-01.02 accepted; read root AGENTS.md, docs/HLD.md, docs/LLD.md and docs/IMPLEMENTATION_PLAN.md.
- Inspect installed Node/npm versions; use a supported Node LTS compatible with the selected Vite release. Report missing prerequisites rather than silently changing the machine.

## Scope
- Initialize Vite + React + strict TypeScript in `apps/web`; use npm and commit-ready package-lock.json. Remove the obsolete web .gitkeep. Do not overwrite unrelated files.
- Configure Tailwind CSS using the integration appropriate to its pinned version, ESLint, Vitest and React Testing Library. Use free/open-source dependencies only; verify compatibility and report versions.
- Establish `src/app`, `src/features`, `src/components`, `src/shared`, `src/styles` as needed; avoid empty abstractions. Configure React Router with a minimal overview placeholder and not-found route.
- Build a restrained desktop-first shell: ContextOps branding, sidebar and main content area. Only implemented navigation should be interactive. No fake inbox, chat data, metrics or authentication.
- Implement light/dark/system theme using CSS variables, accessible theme control, persisted theme preference only, system preference changes and initialization before first paint where practical. Use the LLD palette, readable contrast, keyboard focus and reduced-motion support. Use Lucide icons if needed. No external font/network dependency at runtime.
- Update root README with frontend prerequisites and startup commands. Keep backend unchanged.
- Provide scripts `dev`, `build`, `lint`, `typecheck`, `test` (non-watch). Add tests for shell rendering, routing and theme behavior, including persistence and system preference. Mock browser APIs only where needed.

## Out of scope
Backend integration, auth, real feature screens, TanStack Query/Zustand setup without a current use case, Docker, deployment, CI/CD, and paid services. Do not implement later tasks. Backend mypy verification remains deferred to TASK-01.04.

## Acceptance criteria
- `npm ci`, `npm run lint`, `npm run typecheck`, `npm test`, `npm run build` succeed; report actual results and any blockers.
- Vite starts independently of backend services; shell and not-found route render; theme control works and persists across reloads; no browser console errors during manual verification.
- Lockfile present; node_modules, dist and generated caches ignored; no unrelated changes.
- Report changed files, execution flow (Vite entry → React root → router → shell), design choices and limitations following AGENTS.md. Do not commit or push; stop for review.

## Manual verification
From PowerShell at repository root:

```powershell
cd apps/web
node --version
npm --version
npm ci
npm run lint
npm run typecheck
npm test
npm run build
npm run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

Open http://127.0.0.1:5173/ in a browser. Switch light, dark and system themes; reload; change OS/browser emulated color scheme in system mode. Navigate using keyboard Tab and Enter. Open http://127.0.0.1:5173/nonexistent. Inspect browser console. Stop server with Ctrl+C. From repository root run `git status --short` and `git diff --check`.

## Expected behaviour
- All verification scripts exit 0; tests pass; production build generates dist/.
- ContextOps shell renders without backend running; no invented feature data. Theme switches immediately, persists after reload, and follows system preference in system mode. Keyboard focus is visible. Unknown route displays a clear not-found screen. No uncaught browser errors.
- Git shows only scoped source/config/docs/task changes, not node_modules or dist. Diff check passes.
- If any check fails, report the actual failure; do not claim acceptance. Developer manually verifies and commits locally. GitHub push occurs only after Stage 01 completion. Stop and wait for approval.
