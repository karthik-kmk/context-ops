import { describe, expect, it, vi } from "vitest";

import { fixtureIdentity, fixtureUser } from "../../tests/fixtures/identity";
import { createAuthHttpService } from "../features/auth/authHttp";
import { createEmployeeHttpService } from "../features/employees/employeeHttp";
import { createIdentityHttp } from "./identityHttp";

function json(data: unknown, status = 200, type = "application/json") {
  return new Response(JSON.stringify(data), { status, headers: { "Content-Type": type } });
}

function setup() {
  const fetcher = vi.fn<typeof fetch>();
  const http = createIdentityHttp(fetcher);
  return { fetcher, auth: createAuthHttpService(http), employees: createEmployeeHttpService(http) };
}

function problem(status: number, code: string) {
  return json({
    type: "urn:example:upstream", title: "Unexpected raw title", status: 200,
    detail: "sensitive upstream diagnostic", code, request_id: "request-id",
  }, status, "application/problem+json; charset=utf-8");
}

describe("identity HTTP request contracts", () => {
  it("restores a session through me and supplies only browser-managed credentials", async () => {
    const { fetcher, auth } = setup();
    const signal = new AbortController().signal;
    fetcher.mockResolvedValueOnce(json(fixtureIdentity("admin")));

    expect(await auth.me(signal)).toEqual({ ok: true, data: fixtureIdentity("admin") });
    const [url, options] = fetcher.mock.calls[0];
    expect(url).toBe("/api/v1/auth/me");
    expect(options).toMatchObject({ method: "GET", credentials: "same-origin", cache: "no-store", redirect: "error", signal });
    const headers = new Headers(options?.headers);
    for (const name of ["Authorization", "Cookie", "Origin", "X-CSRF-Token", "Content-Type"]) {
      expect(headers.has(name)).toBe(false);
    }
    expect(options?.body).toBeUndefined();
  });

  it("fetches a fresh CSRF token for login, password change and logout without parsing 204", async () => {
    const { fetcher, auth } = setup();
    const changed = new Response(null, { status: 204 });
    const loggedOut = new Response(null, { status: 204 });
    const inspectChanged = vi.spyOn(changed, "json");
    const inspectLoggedOut = vi.spyOn(loggedOut, "json");
    fetcher
      .mockResolvedValueOnce(json({ csrf_token: "login-nonce" }))
      .mockResolvedValueOnce(json(fixtureIdentity("mandatory")))
      .mockResolvedValueOnce(json({ csrf_token: "session-nonce" }))
      .mockResolvedValueOnce(changed)
      .mockResolvedValueOnce(json({ csrf_token: "post-change-nonce" }))
      .mockResolvedValueOnce(loggedOut);

    const credentials = { email: "mandatory@example.invalid", password: "  old sample password  " };
    const change = { current_password: credentials.password, new_password: "  new sample password  " };
    expect(await auth.login(credentials)).toEqual({ ok: true, data: fixtureIdentity("mandatory") });
    expect(await auth.changePassword(change)).toEqual({ ok: true, data: undefined });
    expect(await auth.logout()).toEqual({ ok: true, data: undefined });
    expect(inspectChanged).not.toHaveBeenCalled();
    expect(inspectLoggedOut).not.toHaveBeenCalled();

    expect(fetcher.mock.calls.map(([url, options]) => [
      url, options?.method, new Headers(options?.headers).get("X-CSRF-Token"), options?.body,
    ])).toEqual([
      ["/api/v1/auth/csrf", "GET", null, undefined],
      ["/api/v1/auth/login", "POST", "login-nonce", JSON.stringify(credentials)],
      ["/api/v1/auth/csrf", "GET", null, undefined],
      ["/api/v1/auth/change-password", "POST", "session-nonce", JSON.stringify(change)],
      ["/api/v1/auth/csrf", "GET", null, undefined],
      ["/api/v1/auth/logout", "POST", "post-change-nonce", undefined],
    ]);
    for (const [, options] of fetcher.mock.calls) {
      expect(options?.credentials).toBe("same-origin");
      expect(options?.cache).toBe("no-store");
      expect(new Headers(options?.headers).has("Origin")).toBe(false);
    }
  });

  it("uses opaque cursor and filter values and all canonical employee mutation routes", async () => {
    const { fetcher, employees } = setup();
    const signal = new AbortController().signal;
    const user = fixtureUser("employee");
    const page = { items: [user], next_cursor: "opaque?/+=", has_more: true };
    const temporary = { employee: user, temporary_password: "synthetic temporary password", expires_at: "2099-01-01T00:00:00Z" };
    const id = "tenant/employee";
    const path = "/api/v1/employees/tenant%2Femployee";
    fetcher.mockResolvedValueOnce(json(page)).mockResolvedValueOnce(json(user));
    for (const [index, status, result] of [
      [1, 201, temporary], [2, 200, user], [3, 200, temporary], [4, 200, user], [5, 200, user],
    ] as const) {
      fetcher.mockResolvedValueOnce(json({ csrf_token: `token-${index}` })).mockResolvedValueOnce(json(result, status));
    }

    const filters = { q: "A+B & C", role: "ADMIN", status: "ACTIVE", limit: 20, cursor: page.next_cursor } as const;
    expect(await employees.list(filters, signal)).toEqual({ ok: true, data: page });
    expect(await employees.detail(id, signal)).toEqual({ ok: true, data: user });
    const create = { email: user.email, full_name: user.full_name, role: user.role };
    expect(await employees.create(create)).toEqual({ ok: true, data: temporary });
    expect(await employees.changeRole(id, { role: "ADMIN" })).toEqual({ ok: true, data: user });
    expect(await employees.resetPassword(id)).toEqual({ ok: true, data: temporary });
    expect(await employees.deactivate(id)).toEqual({ ok: true, data: user });
    expect(await employees.reactivate(id)).toEqual({ ok: true, data: user });

    const [list, detail, ...mutations] = fetcher.mock.calls;
    const url = new URL(String(list[0]), "http://127.0.0.1:5173");
    expect(url.pathname).toBe("/api/v1/employees");
    expect(Object.fromEntries(url.searchParams)).toEqual({ ...filters, limit: "20" });
    expect(list[1]?.signal).toBe(signal);
    expect(detail[0]).toBe(path);
    expect(detail[1]?.signal).toBe(signal);
    expect(mutations.filter((_, index) => index % 2 === 0).map(([url]) => url)).toEqual(Array(5).fill("/api/v1/auth/csrf"));
    expect(mutations.filter((_, index) => index % 2 === 1).map(([url, options]) => [
      url, options?.method, options?.body, new Headers(options?.headers).get("X-CSRF-Token"),
    ])).toEqual([
      ["/api/v1/employees", "POST", JSON.stringify(create), "token-1"],
      [`${path}/role`, "PATCH", JSON.stringify({ role: "ADMIN" }), "token-2"],
      [`${path}/reset-password`, "POST", undefined, "token-3"],
      [`${path}/deactivate`, "POST", undefined, "token-4"],
      [`${path}/reactivate`, "POST", undefined, "token-5"],
    ]);
    expect(localStorage.length + sessionStorage.length).toBe(0);
  });

  it("retains RFC 9457 codes and actual HTTP status while discarding raw diagnostics", async () => {
    const { fetcher, auth, employees } = setup();
    const signal = new AbortController().signal;
    fetcher.mockResolvedValueOnce(problem(401, "UNAUTHENTICATED"))
      .mockResolvedValueOnce(problem(403, "ADMIN_REQUIRED"))
      .mockResolvedValueOnce(problem(400, "INVALID_CURSOR"))
      .mockResolvedValueOnce(new Response("gateway response", { status: 503 }))
      .mockRejectedValueOnce(new Error("sensitive network diagnostic"))
      .mockResolvedValueOnce(json({ user: {} }));
    for (const [result, status, code] of [
      [await auth.me(signal), 401, "UNAUTHENTICATED"],
      [await employees.list({}, signal), 403, "ADMIN_REQUIRED"],
      [await employees.list({ cursor: "invalid" }, signal), 400, "INVALID_CURSOR"],
      [await auth.me(signal), 503, "REQUEST_FAILED"],
      [await auth.me(signal), 503, "SERVICE_UNAVAILABLE"],
      [await auth.me(signal), 502, "INVALID_RESPONSE"],
    ] as const) {
      expect(result).toMatchObject({ ok: false, problem: { status, code } });
      expect(JSON.stringify(result)).not.toContain("sensitive");
      expect(JSON.stringify(result)).not.toContain("Unexpected raw title");
    }
  });

  it.each([
    [403, "INVALID_CSRF"],
    [403, "ORIGIN_DENIED"],
    [409, "LAST_ACTIVE_ADMIN"],
    [429, "RATE_LIMITED"],
  ])("does not replay employee mutations after %i %s", async (status, code) => {
    const { fetcher, employees } = setup();
    fetcher.mockResolvedValueOnce(json({ csrf_token: "one-attempt" })).mockResolvedValueOnce(problem(status, code));
    expect(await employees.deactivate("employee")).toMatchObject({ ok: false, problem: { status, code } });
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("skips mutations when CSRF acquisition fails and does not replay ambiguous failures", async () => {
    const { fetcher, auth } = setup();
    fetcher.mockResolvedValueOnce(problem(503, "AUTH_UNAVAILABLE"));
    expect(await auth.logout()).toMatchObject({ ok: false, problem: { code: "AUTH_UNAVAILABLE" } });
    expect(fetcher).toHaveBeenCalledTimes(1);

    fetcher.mockResolvedValueOnce(json({ csrf_token: "one-attempt" }))
      .mockRejectedValueOnce(new Error("connection cut after applying mutation"));
    expect(await auth.logout()).toMatchObject({ ok: false, problem: { code: "SERVICE_UNAVAILABLE" } });
    expect(fetcher).toHaveBeenCalledTimes(3);
  });
});
