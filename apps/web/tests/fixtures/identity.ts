import type { AuthResponse, AuthService, UserResponse } from "../../src/features/auth/authService";
import type { EmployeeService } from "../../src/features/employees/employeeService";
import { apiFailure } from "../../src/shared/apiResult";
import type { ApiResult } from "../../src/shared/apiResult";

export type FixtureAccount = "admin" | "employee" | "mandatory";
export const fixturePassword = "contextops fixture password";
const tenant = { id: "fixture-tenant", name: "Example Company", slug: "example" };

export function fixtureUser(account: FixtureAccount): UserResponse {
  return {
    id: account, tenant_id: tenant.id, email: `${account}@example.invalid`,
    full_name: { admin: "Avery Admin", employee: "Morgan Lee", mandatory: "Robin Patel" }[account],
    role: account === "admin" ? "ADMIN" : "EMPLOYEE", status: "ACTIVE",
    must_change_password: account === "mandatory",
    created_at: "2026-01-02T10:00:00Z", last_login_at: null,
  };
}

export function fixtureIdentity(account: FixtureAccount): AuthResponse {
  return { user: fixtureUser(account), tenant, session_expires_at: "2099-01-03T10:00:00Z" };
}

function success<T>(data: T): ApiResult<T> { return { ok: true, data }; }

const unauthorized = () => apiFailure(401, "UNAUTHENTICATED", "Sign in required");
const denied = () => apiFailure(403, "ADMIN_REQUIRED", "Administrator required");
const missing = () => apiFailure(404, "EMPLOYEE_NOT_FOUND", "Employee not found");

export function createIdentityFixture(initial?: FixtureAccount, delayMs = 0) {
  const users = new Map<string, UserResponse>();
  const passwords = new Map<string, string>();
  let current: string | null = initial ?? null;
  let sequence = 0;

  for (const account of ["admin", "employee", "mandatory"] as const) {
    const user = fixtureUser(account);
    users.set(user.id, user);
    passwords.set(user.id, fixturePassword);
  }
  for (let index = 1; index <= 20; index++) {
    const id = `directory-${index}`;
    users.set(id, {
      ...fixtureUser("employee"), id, email: `employee-${index}@example.invalid`,
      full_name: `Directory Employee ${index}`,
      status: index % 4 === 0 ? "INACTIVE" : "ACTIVE",
      created_at: new Date(Date.UTC(2025, 11, index)).toISOString(),
    });
  }

  async function delay() {
    if (delayMs > 0) await new Promise((resolve) => setTimeout(resolve, delayMs));
  }

  function actor(): UserResponse | undefined {
    return current === null ? undefined : users.get(current);
  }

  function canAdmin() {
    const user = actor();
    return user?.role === "ADMIN" && user.status === "ACTIVE" && !user.must_change_password;
  }

  function temporary(employee: UserResponse) {
    const temporary_password = `fixture-temporary-${++sequence}-password`;
    passwords.set(employee.id, temporary_password);
    return success({ employee, temporary_password, expires_at: new Date(Date.now() + 86_400_000).toISOString() });
  }

  function changeEmployee(id: string, patch: Partial<Pick<UserResponse, "role" | "status">>) {
    if (!canAdmin()) return denied();
    const target = users.get(id);
    if (!target) return missing();
    const removingAdmin = target.role === "ADMIN" && target.status === "ACTIVE" &&
      (patch.role === "EMPLOYEE" || patch.status === "INACTIVE");
    if (removingAdmin && [...users.values()].filter((row) => row.role === "ADMIN" && row.status === "ACTIVE").length === 1) {
      return apiFailure(409, "LAST_ACTIVE_ADMIN", "Last active administrator");
    }
    if (id === current && removingAdmin) return apiFailure(403, "SELF_MANAGEMENT_FORBIDDEN", "Self-management forbidden");
    const employee = { ...target, ...patch };
    users.set(id, employee);
    return success(employee);
  }

  const authService: AuthService = {
    async me() {
      await delay();
      const user = actor();
      return user?.status === "ACTIVE" ? success({ ...fixtureIdentity("admin"), user }) : unauthorized();
    },
    async login(input) {
      await delay();
      const user = [...users.values()].find((candidate) => candidate.email === input.email.toLowerCase());
      if (user?.status !== "ACTIVE" || passwords.get(user.id) !== input.password) {
        return apiFailure(401, "INVALID_CREDENTIALS", "Invalid credentials");
      }
      current = user.id;
      return success({ ...fixtureIdentity("admin"), user });
    },
    async logout() {
      await delay();
      current = null;
      return success(undefined);
    },
    async changePassword(input) {
      await delay();
      const user = actor();
      if (!user) return unauthorized();
      if (passwords.get(user.id) !== input.current_password) return apiFailure(401, "INVALID_CREDENTIALS", "Invalid credentials");
      passwords.set(user.id, input.new_password);
      users.set(user.id, { ...user, must_change_password: false });
      current = null;
      return success(undefined);
    },
  };

  const employeeService: EmployeeService = {
    async list(query) {
      await delay();
      if (!canAdmin()) return denied();
      const q = query.q?.toLowerCase();
      const scope = JSON.stringify([q ?? "", query.role ?? "", query.status ?? ""]);
      const offset = query.cursor ? Number(query.cursor.slice(scope.length + 1)) : 0;
      if (query.cursor && (!query.cursor.startsWith(scope + ":") || !Number.isSafeInteger(offset) || offset < 0)) {
        return apiFailure(400, "INVALID_CURSOR", "Invalid cursor");
      }
      const limit = query.limit ?? 20;
      const rows = [...users.values()].filter((user) =>
        (!query.role || user.role === query.role) && (!query.status || user.status === query.status) &&
        (!q || user.full_name.toLowerCase().includes(q) || user.email.includes(q)),
      ).sort((a, b) => b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id));
      const end = offset + limit;
      return success({ items: rows.slice(offset, end), has_more: end < rows.length, next_cursor: end < rows.length ? scope + ":" + end : null });
    },
    async detail(id) {
      await delay();
      if (!canAdmin()) return denied();
      const user = users.get(id);
      return user ? success(user) : missing();
    },
    async create(input) {
      await delay();
      if (!canAdmin()) return denied();
      if ([...users.values()].some((user) => user.email === input.email)) {
        return apiFailure(409, "DUPLICATE_EMAIL", "Duplicate email");
      }
      const id = `new-${++sequence}`;
      const employee: UserResponse = {
        ...input, id, tenant_id: tenant.id, status: "ACTIVE", must_change_password: true,
        created_at: new Date().toISOString(), last_login_at: null,
      };
      users.set(id, employee);
      return temporary(employee);
    },
    async changeRole(id, input) { await delay(); return changeEmployee(id, input); },
    async resetPassword(id) {
      await delay();
      if (!canAdmin()) return denied();
      if (id === current) return apiFailure(403, "SELF_MANAGEMENT_FORBIDDEN", "Self-management forbidden");
      const user = users.get(id);
      if (!user) return missing();
      const employee = { ...user, must_change_password: true };
      users.set(id, employee);
      return temporary(employee);
    },
    async deactivate(id) { await delay(); return changeEmployee(id, { status: "INACTIVE" }); },
    async reactivate(id) { await delay(); return changeEmployee(id, { status: "ACTIVE" }); },
  };

  return { authService, employeeService };
}
