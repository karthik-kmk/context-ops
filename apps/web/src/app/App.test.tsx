import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { themeStorageKey } from "../shared/theme";
import { App } from "./App";

const systemTheme = new EventTarget();
let prefersDark = false;

function renderApp(path = "/") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  );
}

function changeSystemTheme(dark: boolean) {
  prefersDark = dark;
  act(() => systemTheme.dispatchEvent(new Event("change")));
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
  delete document.documentElement.dataset.theme;
  vi.unstubAllGlobals();
});

describe("application shell", () => {
  it("renders the overview and marks the current navigation link", () => {
    renderApp();

    expect(screen.getByText("ContextOps")).toBeTruthy();
    expect(screen.getByRole("main").contains(screen.getByRole("heading", { name: "Overview" }))).toBe(true);
    const nav = screen.getByRole("navigation", { name: "Main navigation" });
    expect(nav.querySelector("a")?.getAttribute("aria-current")).toBe("page");
  });

  it("offers navigation back to the overview from an unknown route", () => {
    renderApp("/nonexistent");
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeTruthy();

    fireEvent.click(screen.getByRole("link", { name: "Back to overview" }));

    expect(screen.getByRole("heading", { name: "Overview" })).toBeTruthy();
  });
});

describe("theme", () => {
  it("applies an explicit selection and restores it when mounted again", () => {
    const first = renderApp();
    fireEvent.change(screen.getByLabelText("Theme"), { target: { value: "dark" } });

    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(localStorage.getItem(themeStorageKey)).toBe("dark");
    first.unmount();

    renderApp();
    expect((screen.getByLabelText("Theme") as HTMLSelectElement).value).toBe("dark");
    changeSystemTheme(false);
    expect(document.documentElement.dataset.theme).toBe("dark");
  });

  it("uses the system for an invalid preference and follows system changes only in system mode", () => {
    localStorage.setItem(themeStorageKey, "invalid");
    changeSystemTheme(true);
    renderApp();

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


describe("standalone authentication routes", () => {
  it.each([
    ["/login", "Sign in"],
    ["/change-password", "Change password"],
  ])("renders %s outside the application shell", (path, heading) => {
    renderApp(path);
    expect(screen.getByRole("main").contains(screen.getByRole("heading", { name: heading }))).toBe(true);
    expect(screen.queryByRole("navigation", { name: "Main navigation" })).toBeNull();
    fireEvent.change(screen.getByLabelText("Theme"), { target: { value: "dark" } });
    expect(document.documentElement.dataset.theme).toBe("dark");
  });

  it("reports live sign-in as unavailable and leaves browser storage empty", async () => {
    renderApp("/login");
    fireEvent.change(screen.getByLabelText("Work email"), { target: { value: "employee@example.invalid" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "synthetic password phrase" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect((await screen.findByRole("alert")).textContent).toBe("Sign-in is unavailable in this build.");
    expect(screen.queryByRole("heading", { name: "Overview" })).toBeNull();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });
});
