import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createIdentityFixture, fixtureIdentity, fixturePassword, fixtureUser } from "../../tests/fixtures/identity";
import type { FixtureAccount } from "../../tests/fixtures/identity";
import { createAuthHttpService } from "../features/auth/authHttp";
import type { ChangePasswordInput, LoginInput } from "../features/auth/submission";
import { createEmployeeHttpService } from "../features/employees/employeeHttp";
import type { CreateEmployee, EmployeeQuery } from "../features/employees/employeeService";
import type { ApiResult } from "../shared/apiResult";
import { createIdentityHttp } from "../shared/identityHttp";
import { App } from "./App";

const origin = "http://127.0.0.1:5173";

function json(data: unknown, status = 200, contentType = "application/json") {
  return new Response(JSON.stringify(data), { status, headers: { "Content-Type": contentType } });
}

function problem(status: number, code: string) {
  return json({ status, code, detail: "Private diagnostic", request_id: "test-id" }, status, "application/problem+json");
}

function response<T>(result: ApiResult<T>, status = 200): Response {
  if (!result.ok) return problem(result.problem.status, result.problem.code);
  return status === 204 ? new Response(null, { status }) : json(result.data, status);
}

function mockHttp(account?: FixtureAccount) {
  const { authService: auth, employeeService: employees } = createIdentityFixture(account);
  let counter = 0;
  return vi.fn<typeof fetch>(async (input, options) => {
    const url = new URL(String(input), origin);
    const method = options?.method ?? "GET";
    const signal = options?.signal ?? new AbortController().signal;
    if (url.pathname === "/api/v1/auth/csrf") return json({ csrf_token: `step-${++counter}` });
    if (url.pathname === "/api/v1/auth/me") return response(await auth.me(signal));
    if (method !== "GET" && new Headers(options?.headers).get("X-CSRF-Token") !== `step-${counter}`) {
      return problem(403, "INVALID_CSRF");
    }
    const body: unknown = typeof options?.body === "string" ? JSON.parse(options.body) : undefined;
    switch (url.pathname) {
      case "/api/v1/auth/login": return response(await auth.login(body as LoginInput));
      case "/api/v1/auth/logout": return response(await auth.logout(), 204);
      case "/api/v1/auth/change-password": return response(await auth.changePassword(body as ChangePasswordInput), 204);
      case "/api/v1/employees": {
        if (method === "POST") return response(await employees.create(body as CreateEmployee), 201);
        const { q, role, status, cursor, limit } = Object.fromEntries(url.searchParams);
        return response(await employees.list({ q, role, status, cursor, limit: Number(limit) } as EmployeeQuery, signal));
      }
    }
    const [, id, operation] = url.pathname.match(/^\/api\/v1\/employees\/([^/]+)(?:\/([^/]+))?$/) ?? [];
    if (!id) return problem(404, "NOT_FOUND");
    switch (operation) {
      case "role": return response(await employees.changeRole(id, body as Pick<CreateEmployee, "role">));
      case "deactivate": return response(await employees.deactivate(id));
      case "reactivate": return response(await employees.reactivate(id));
      case "reset-password": return response(await employees.resetPassword(id));
      default: return response(await employees.detail(id, signal));
    }
  });
}

function mount(path: string, fetcher: typeof fetch) {
  const http = createIdentityHttp(fetcher);
  render(
    <MemoryRouter initialEntries={[path]}>
      <App authService={createAuthHttpService(http)} employeeService={createEmployeeHttpService(http)} />
    </MemoryRouter>,
  );
}

function enter(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

function login(account: FixtureAccount, password = fixturePassword) {
  enter("Work email", `${account}@example.invalid`);
  enter("Password", password);
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

function screenResumed() {
  Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
  fireEvent(document, new Event("visibilitychange"));
}

beforeEach(() => {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value(this: HTMLDialogElement) { this.open = true; } },
    close: { configurable: true, value(this: HTMLDialogElement) { this.open = false; } },
  });
});

afterEach(() => {
  cleanup();
  Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
  Reflect.deleteProperty(HTMLDialogElement.prototype, "close");
  Reflect.deleteProperty(document, "visibilityState");
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("identity screens with the HTTP adapters", () => {
  it("handles invalid login and mandatory change, then signs in with the replacement password", async () => {
    const fetcher = mockHttp();
    mount("/overview", fetcher);
    expect(screen.getByRole("heading", { name: "Checking session" })).toBeTruthy();
    await screen.findByRole("heading", { name: "Sign in" });
    login("mandatory", "incorrect fixture password");
    expect((await screen.findByRole("alert")).textContent).toBe("The email or password is incorrect.");
    expect(screen.queryByText("Private diagnostic")).toBeNull();

    login("mandatory");
    await screen.findByRole("heading", { name: "Change password" });
    expect(screen.queryByRole("navigation", { name: "Main navigation" })).toBeNull();
    enter("Current password", fixturePassword);
    enter("New password", "  replacement fixture password  ");
    enter("Confirm new password", "  replacement fixture password  ");
    fireEvent.click(screen.getByRole("button", { name: "Change password" }));
    await screen.findByRole("heading", { name: "Sign in" });
    login("mandatory", "  replacement fixture password  ");
    await screen.findByRole("heading", { name: "Overview" });
    expect(screen.queryByRole("link", { name: "Employees" })).toBeNull();
    expect(localStorage.length + sessionStorage.length).toBe(0);
  });

  it("restores an administrator and keeps the shell closed after ambiguous logout failure", async () => {
    const fetcher = mockHttp("admin");
    const server = fetcher.getMockImplementation()!;
    fetcher.mockImplementation(async (input, options) => {
      if (String(input) === "/api/v1/auth/logout") {
        fetcher.mockImplementation(server);
        throw new Error("Connection lost after sending credentials");
      }
      return server(input, options);
    });
    mount("/admin/employees", fetcher);
    await screen.findByRole("button", { name: "View Morgan Lee" });
    expect(screen.getByRole("link", { name: "Employees" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    await screen.findByRole("heading", { name: "Sign-out incomplete" });
    expect(screen.queryByRole("navigation", { name: "Main navigation" })).toBeNull();
    expect(screen.queryByRole("button", { name: "View Morgan Lee" })).toBeNull();
    expect(fetcher.mock.calls.filter(([url]) => url === "/api/v1/auth/logout")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Retry sign-out" }));
    await screen.findByRole("heading", { name: "Sign in" });
  });

  it("distinguishes an unavailable me from a server-revoked session and ignores its stale list", async () => {
    const fetcher = mockHttp("admin");
    const server = fetcher.getMockImplementation()!;
    let me = 0;
    let pending!: (response: Response) => void;
    fetcher.mockImplementation(async (input, options) => {
      if (String(input) === "/api/v1/auth/me") {
        me++;
        if (me === 1) return problem(503, "AUTH_UNAVAILABLE");
        if (me === 3) return problem(401, "UNAUTHENTICATED");
      }
      if (String(input).startsWith("/api/v1/employees?")) {
        return new Promise<Response>((resolve) => { pending = resolve; });
      }
      return server(input, options);
    });
    mount("/admin/employees", fetcher);
    await screen.findByRole("heading", { name: "Session unavailable" });
    fireEvent.click(screen.getByRole("button", { name: "Retry session check" }));
    await screen.findByRole("heading", { name: "Employees" });
    await waitFor(() => expect(pending).toBeTypeOf("function"));
    const oldSignal = fetcher.mock.calls.find(([url]) => String(url).includes("/employees?"))?.[1]?.signal;
    screenResumed();

    await screen.findByRole("heading", { name: "Sign in" });
    expect(oldSignal?.aborted).toBe(true);
    await act(async () => pending(json({ items: [fixtureUser("admin")], has_more: false, next_cursor: null })));
    login("employee");
    await screen.findByRole("heading", { name: "Overview" });
    expect(screen.queryByRole("link", { name: "Employees" })).toBeNull();
    expect(screen.queryByText("Avery Admin")).toBeNull();
  });

  it("discards a session refresh that resolves after sign-out and account change", async () => {
    const fetcher = mockHttp("admin");
    const server = fetcher.getMockImplementation()!;
    let delayed!: (response: Response) => void;
    let readings = 0;
    fetcher.mockImplementation((input, options) => {
      if (input === "/api/v1/auth/me" && ++readings === 2) {
        return new Promise<Response>((resolve) => { delayed = resolve; });
      }
      return server(input, options);
    });
    mount("/overview", fetcher);
    await screen.findByRole("link", { name: "Employees" });
    screenResumed();
    await waitFor(() => expect(delayed).toBeTypeOf("function"));
    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    await screen.findByRole("heading", { name: "Sign in" });
    login("employee");
    await screen.findByRole("heading", { name: "Overview" });

    await act(async () => delayed(json(fixtureIdentity("admin"))));

    expect(screen.queryByRole("link", { name: "Employees" })).toBeNull();
    expect(screen.getByRole("heading", { name: "Overview" })).toBeTruthy();
  });

  it("clears the old directory page when the same account restores a different session", async () => {
    const fetcher = mockHttp("admin");
    const server = fetcher.getMockImplementation()!;
    let restored = false;
    fetcher.mockImplementation((input, options) => {
      if (input === "/api/v1/auth/me" && restored) {
        return Promise.resolve(json({ ...fixtureIdentity("admin"), session_expires_at: "2099-01-04T10:00:00Z" }));
      }
      return server(input, options);
    });
    mount("/admin/employees", fetcher);
    await screen.findByRole("button", { name: "View Morgan Lee" });
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await screen.findByText("Page 2");

    restored = true;
    screenResumed();

    await screen.findByText("Page 1");
    expect(await screen.findByRole("button", { name: "View Morgan Lee" })).toBeTruthy();
  });

  it("rechecks an employee directory 403 and removes access after a role change", async () => {
    const fetcher = mockHttp("admin");
    let identityRequests = 0;
    fetcher.mockImplementation(async (input) => {
      if (input === "/api/v1/auth/me") {
        const previous = fixtureIdentity("admin");
        return json(++identityRequests === 1 ? previous : {
          ...previous, user: { ...previous.user, role: "EMPLOYEE" },
        });
      }
      return problem(403, "ADMIN_REQUIRED");
    });
    mount("/admin/employees", fetcher);
    await screen.findByRole("heading", { name: "Access denied" });
    expect(screen.queryByRole("link", { name: "Employees" })).toBeNull();
    expect(identityRequests).toBe(2);
    expect(fetcher.mock.calls.filter(([url]) => String(url).startsWith("/api/v1/employees"))).toHaveLength(1);
  });

  it("ends an idle UI session when the server-supplied absolute expiry arrives", async () => {
    vi.useFakeTimers();
    const expires = new Date(Date.now() + 5000).toISOString();
    const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ ...fixtureIdentity("employee"), session_expires_at: expires }));
    await act(async () => mount("/overview", fetcher));
    expect(screen.getByRole("heading", { name: "Overview" })).toBeTruthy();
    await act(async () => vi.advanceTimersByTimeAsync(5000));
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeTruthy();
  });

  it("handles real adapter employee lifecycle and clears both one-time passwords", async () => {
    const fetcher = mockHttp("admin");
    mount("/admin/employees", fetcher);
    await screen.findByRole("button", { name: "View Morgan Lee" });
    fireEvent.click(screen.getByRole("button", { name: "Add employee" }));
    let dialog = within(screen.getByRole("dialog", { name: "Add employee" }));
    fireEvent.change(dialog.getByLabelText("Full name"), { target: { value: "HTTP Employee" } });
    fireEvent.change(dialog.getByLabelText("Work email"), { target: { value: "http-employee@example.invalid" } });
    fireEvent.click(dialog.getByRole("button", { name: "Create employee" }));
    dialog = within(await screen.findByRole("dialog", { name: "Temporary password" }));
    const created = dialog.getByText(/^fixture-temporary-/).textContent!;
    fireEvent.click(dialog.getByRole("button", { name: "Close" }));
    expect(screen.queryByText(created)).toBeNull();

    async function manage() {
      fireEvent.click(await screen.findByRole("button", { name: "View HTTP Employee" }));
      const details = within(screen.getByRole("dialog", { name: "Employee details" }));
      await details.findByText("http-employee@example.invalid");
      return details;
    }

    dialog = await manage();
    fireEvent.click(dialog.getByRole("button", { name: "Change role" }));
    fireEvent.change(dialog.getByLabelText("New role"), { target: { value: "ADMIN" } });
    fireEvent.click(dialog.getByRole("button", { name: "Apply role" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(within(await screen.findByRole("row", { name: /HTTP Employee/ })).getByText("Administrator")).toBeTruthy();

    dialog = await manage();
    fireEvent.click(dialog.getByRole("button", { name: "Reset password" }));
    fireEvent.click(dialog.getByRole("button", { name: "Reset password" }));
    dialog = within(await screen.findByRole("dialog", { name: "Temporary password" }));
    const reset = dialog.getByText(/^fixture-temporary-/).textContent!;
    expect(reset).not.toBe(created);
    fireEvent.click(dialog.getByRole("button", { name: "Close" }));
    expect(screen.queryByText(reset)).toBeNull();

    for (const [action, status] of [["Deactivate", "Inactive"], ["Reactivate", "Active"]]) {
      dialog = await manage();
      fireEvent.click(dialog.getByRole("button", { name: `${action} employee` }));
      fireEvent.click(dialog.getByRole("button", { name: action }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      expect(within(await screen.findByRole("row", { name: /HTTP Employee/ })).getByText(status)).toBeTruthy();
    }
    expect(fetcher.mock.calls.filter(([url]) => String(url).endsWith("/auth/csrf"))).toHaveLength(5);
    expect(localStorage.length + sessionStorage.length).toBe(0);
  });
});
