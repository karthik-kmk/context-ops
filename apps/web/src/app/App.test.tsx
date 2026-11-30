import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createIdentityFixture, fixtureIdentity, fixturePassword } from "../../tests/fixtures/identity";
import type { FixtureAccount } from "../../tests/fixtures/identity";
import { unavailableAuthService } from "../features/auth/authService";
import type { AuthResponse, AuthService } from "../features/auth/authService";
import type { EmployeeService } from "../features/employees/employeeService";
import { apiFailure } from "../shared/apiResult";
import type { ApiResult } from "../shared/apiResult";
import { themeStorageKey } from "../shared/theme";
import { App } from "./App";

const systemTheme = new EventTarget();
let prefersDark = false;

function NavigationProbe() {
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <>
      <output data-testid="path">{location.pathname}</output>
      <button type="button" onClick={() => void navigate("/admin/employees")}>Open protected URL</button>
    </>
  );
}

function renderApp(path = "/", authService?: AuthService, employeeService?: EmployeeService) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App authService={authService} employeeService={employeeService} />
      <NavigationProbe />
    </MemoryRouter>,
  );
}

function changeSystemTheme(dark: boolean) {
  prefersDark = dark;
  act(() => systemTheme.dispatchEvent(new Event("change")));
}

function enter(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

function signIn(account: FixtureAccount, password = fixturePassword) {
  enter("Work email", `${account}@example.invalid`);
  enter("Password", password);
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

beforeEach(() => {
  prefersDark = false;
  vi.stubGlobal("matchMedia", () => ({
    get matches() { return prefersDark; },
    addEventListener: systemTheme.addEventListener.bind(systemTheme),
    removeEventListener: systemTheme.removeEventListener.bind(systemTheme),
  }));
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  sessionStorage.clear();
  delete document.documentElement.dataset.theme;
  vi.unstubAllGlobals();
});

describe("session and routing", () => {
  it.each(["/overview", "/admin/employees"])("keeps %s hidden during initialization and redirects a guest", async (path) => {
    let finish!: (result: ApiResult<AuthResponse>) => void;
    const auth = {
      ...unavailableAuthService,
      me: vi.fn(() => new Promise<ApiResult<AuthResponse>>((resolve) => { finish = resolve; })),
    };
    renderApp(path, auth);

    expect(screen.getByRole("heading", { name: "Checking session" })).toBeTruthy();
    expect(screen.queryByRole("navigation", { name: "Main navigation" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Employees" })).toBeNull();

    await act(async () => finish(apiFailure(401, "UNAUTHENTICATED", "Sign in required")));
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeTruthy();
    expect(screen.getByTestId("path").textContent).toBe("/login");
  });

  it("safely recovers from a session initialization error", async () => {
    const auth = {
      ...unavailableAuthService,
      me: vi.fn<AuthService["me"]>()
        .mockRejectedValueOnce(new Error("internal error with private content"))
        .mockResolvedValueOnce({ ok: true, data: fixtureIdentity("employee") }),
    };
    renderApp("/overview", auth);

    expect((await screen.findByRole("alert")).textContent).toBe("Your session could not be checked.");
    expect(screen.queryByText("internal error with private content")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Retry session check" }));
    expect(await screen.findByRole("heading", { name: "Overview" })).toBeTruthy();
  });

  it("renders the overview and marks the current navigation link", async () => {
    const { authService } = createIdentityFixture("employee");
    renderApp("/", authService);

    const overview = await screen.findByRole("heading", { name: "Overview" });
    expect(screen.getByText("ContextOps")).toBeTruthy();
    expect(screen.getByRole("main").contains(overview)).toBe(true);
    const nav = screen.getByRole("navigation", { name: "Main navigation" });
    expect(nav.querySelector("a")?.getAttribute("aria-current")).toBe("page");
    expect(screen.getByTestId("path").textContent).toBe("/overview");
  });

  it("offers navigation back to the overview from an unknown route", async () => {
    renderApp("/nonexistent", createIdentityFixture("employee").authService);
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeTruthy();

    fireEvent.click(screen.getByRole("link", { name: "Back to overview" }));

    expect(await screen.findByRole("heading", { name: "Overview" })).toBeTruthy();
  });

  it("denies an employee access to the directory and omits the admin navigation link", async () => {
    const { authService, employeeService } = createIdentityFixture("employee");
    const list = vi.spyOn(employeeService, "list");
    renderApp("/admin/employees", authService, employeeService);
    expect(await screen.findByRole("heading", { name: "Access denied" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Employees" })).toBeNull();
    expect(list).not.toHaveBeenCalled();
  });

  it("admits an administrator after sign-in, then clears the directory on logout", async () => {
    const { authService, employeeService } = createIdentityFixture();
    renderApp("/login", authService, employeeService);
    await screen.findByRole("heading", { name: "Sign in" });
    signIn("admin");
    expect(await screen.findByRole("heading", { name: "Overview" })).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "Employees" }));
    expect(await screen.findByRole("heading", { name: "Employees" })).toBeTruthy();
    expect(await screen.findByRole("button", { name: "View Morgan Lee" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "View Morgan Lee" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Open protected URL" }));
    await waitFor(() => expect(screen.getByTestId("path").textContent).toBe("/login"));
    signIn("employee");
    expect(await screen.findByRole("heading", { name: "Overview" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Employees" })).toBeNull();
  });

  it("requires a password change and a fresh sign-in before reopening the shell", async () => {
    const { authService } = createIdentityFixture();
    renderApp("/overview", authService);
    await screen.findByRole("heading", { name: "Sign in" });
    signIn("mandatory");
    expect(await screen.findByRole("heading", { name: "Change password" })).toBeTruthy();
    expect(screen.queryByRole("navigation", { name: "Main navigation" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Open protected URL" }));
    await waitFor(() => expect(screen.getByTestId("path").textContent).toBe("/change-password"));

    const replacement = "  changed temporary password  ";
    enter("Current password", fixturePassword);
    enter("New password", replacement);
    enter("Confirm new password", replacement);
    fireEvent.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Open protected URL" }));
    await waitFor(() => expect(screen.getByTestId("path").textContent).toBe("/login"));
    signIn("mandatory", fixturePassword);
    expect((await screen.findByRole("alert")).textContent).toBe("The email or password is incorrect.");
    signIn("mandatory", replacement);
    expect(await screen.findByRole("heading", { name: "Overview" })).toBeTruthy();
  });

  it("keeps the shell closed when leaving mandatory change fails to sign out", async () => {
    const { authService } = createIdentityFixture("mandatory");
    const logout = authService.logout;
    const attempts = vi.spyOn(authService, "logout")
      .mockResolvedValueOnce(apiFailure(503, "SERVICE_UNAVAILABLE", "Unavailable"))
      .mockImplementation(logout);
    renderApp("/admin/employees", authService);

    await screen.findByRole("heading", { name: "Change password" });
    fireEvent.click(screen.getByRole("button", { name: "Back to sign in" }));
    expect(await screen.findByRole("heading", { name: "Sign-out incomplete" })).toBeTruthy();
    expect(screen.queryByRole("navigation", { name: "Main navigation" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Open protected URL" }));
    expect(screen.queryByRole("heading", { name: "Employees" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Retry sign-out" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeTruthy();
    expect(attempts).toHaveBeenCalledTimes(2);
  });

  it("reports production sign-in as unavailable and leaves browser storage empty", async () => {
    renderApp("/login");
    await screen.findByRole("heading", { name: "Sign in" });
    signIn("employee");

    expect((await screen.findByRole("alert")).textContent).toBe("Sign-in is unavailable in this build.");
    expect(screen.queryByRole("heading", { name: "Overview" })).toBeNull();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });
});

describe("theme", () => {
  it("applies an explicit selection and restores it when mounted again", async () => {
    const first = renderApp("/login");
    await screen.findByRole("heading", { name: "Sign in" });
    fireEvent.change(screen.getByLabelText("Theme"), { target: { value: "dark" } });

    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(localStorage.getItem(themeStorageKey)).toBe("dark");
    first.unmount();

    renderApp("/login");
    await screen.findByRole("heading", { name: "Sign in" });
    expect((screen.getByLabelText("Theme") as HTMLSelectElement).value).toBe("dark");
    changeSystemTheme(false);
    expect(document.documentElement.dataset.theme).toBe("dark");
  });

  it("uses the system for an invalid preference and follows system changes only in system mode", async () => {
    localStorage.setItem(themeStorageKey, "invalid");
    changeSystemTheme(true);
    renderApp("/login");
    await screen.findByRole("heading", { name: "Sign in" });

    expect(document.documentElement.dataset.theme).toBe("dark");
    changeSystemTheme(false);
    expect(document.documentElement.dataset.theme).toBe("light");

    fireEvent.change(screen.getByLabelText("Theme"), { target: { value: "light" } });
    changeSystemTheme(true);
    expect(document.documentElement.dataset.theme).toBe("light");

    fireEvent.change(screen.getByLabelText("Theme"), { target: { value: "system" } });
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(localStorage.getItem(themeStorageKey)).toBe("system");
  });
});
