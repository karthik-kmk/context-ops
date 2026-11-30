# TASK-03.02 — Password hashing and administrator bootstrap CLI

## Objective
Create the first company and administrator securely, using the identity foundation from TASK-03.01.

## Implementation
- Follow AGENTS.md and the canonical BRD, HLD, LLD, DATABASE and API_CONTRACTS documents. Inspect existing identity mappings, repositories, grants and UoW before coding.
- Implement a password hashing port and Argon2id adapter using a maintained openly licensed library. Verify dependency compatibility and license; request approval for new dependencies as required by AGENTS.md. Pin and lock approved dependencies.
- Enforce the documented password policy (15–128 characters); preserve passwords exactly, never silently trim or truncate. Support verification and rehash detection. Generate temporary passwords using a cryptographically secure generator for later employee management.
- Implement `contextops bootstrap-admin` as an interactive operator CLI. Prompt for company, administrator details and password with hidden entry and confirmation. Normalize email according to existing identity rules. Never pass passwords as command-line arguments or log them.
- Create tenant and first administrator atomically with the documented initial status and role. Make repeated bootstrap safe: do not overwrite an existing account, reset passwords, or create additional tenants in R1. Handle concurrent bootstrap attempts safely. Use the existing transaction foundation where appropriate.
- Inspect existing database permissions for bootstrap. Keep operator privileges separate from API runtime credentials; do not broaden runtime grants, disable RLS, or embed administrator credentials in the API. If a dedicated bootstrap function, role, or forward migration is necessary, propose the narrow design and obtain approval before implementing it. Never edit applied migrations.
- Keep domain/application logic independent of SQLAlchemy and CLI details. Update README with exact native/Compose operator commands and expected outcomes.

## Verification
- Unit tests: password policy boundaries, correct/incorrect password, unique salted hashes, malformed hash handling, temporary password generation, and rehash detection.
- Real PostgreSQL tests: atomic tenant/admin creation, rollback on failure, duplicate and concurrent bootstrap, no overwrite, correct role/status, hash-only persistence, restricted runtime access. Use disposable fixtures and real logins; no SQLite.
- Run existing regression harness, Ruff lint/format, mypy, lockfile and Git whitespace checks. Verify readiness and Flyway validation. Do not create a real administrator in the existing local volume without explicit operator approval.

## Manual verification and expected behavior
1. Run the documented bootstrap CLI against a disposable database. Enter valid company/admin details and a password interactively. Expect success and one tenant with one administrator.
2. Repeat with the same details. Expect a safe already-initialized result, unchanged IDs and password hash. Try different details; expect no second tenant.
3. Try a short password and mismatched confirmation. Expect rejection and no partial records.
4. Inspect non-secret tenant/user fields in DBeaver. Expect correct ownership and role; do not display or copy hashes. Verify the app login cannot directly read password hashes.
5. Run the documented integration harness; expect all tests passing with no database skips. Flyway validates and both health endpoints return 200.
6. Once reviewed, the developer may explicitly run bootstrap against the local development database to create the real administrator.

## Boundaries
No authentication endpoints, session issuance, employee CRUD, frontend, or broad grant changes. Administrator session revocation and last-active-admin locking remain for TASK-03.04. Stop after this task; report actual results, files, decisions, limitations and manual commands. Do not commit, push, or start another task.
