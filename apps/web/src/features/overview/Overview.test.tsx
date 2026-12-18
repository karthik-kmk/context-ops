import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { createIdentityFixture } from "../../../tests/fixtures/identity";
import { App } from "../../app/App";

const approvals = "/api/v1/actions?status=AWAITING_APPROVAL&limit=3";
const conversations = "/api/v1/conversations?limit=3";
const action = {
  id: "a1", action_type: "SEND_EMAIL", status: "AWAITING_APPROVAL", origin: "AGENT",
  current_version: { version_number: 2, payload: { subject: "Private proposal" } },
};
const conversation = {
  id: "c1", mode: "KNOWLEDGE", title: "Policy question", updated_at: "2026-01-01", active_execution_id: null,
};
function page(items: unknown[], next_cursor: string | null = null) {
  return new Response(JSON.stringify({ items, next_cursor, has_more: next_cursor !== null }));
}

function mount(handler: (path: string, options: RequestInit) => Response | Promise<Response>, guest = false) {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  const requests = vi.fn(handler);
  vi.stubGlobal("fetch", requests);
  render(<MemoryRouter initialEntries={["/overview"]}>
    <App authService={createIdentityFixture(guest ? undefined : "employee").authService} />
  </MemoryRouter>);
  return requests;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("does not request private data before authentication", async () => {
  const requests = mount(() => page([]), true);
  await screen.findByText("Work email");
  expect(requests).not.toHaveBeenCalled();
  expect(screen.queryByRole("navigation")).toBeNull();
});

it("links to all four workspaces and uses bounded, cookie-authenticated summaries without chasing cursors", async () => {
  const requests = mount(path => page([path === approvals ? action : conversation], "more"));
  const nav = within(await screen.findByRole("navigation", { name: "Quick links" }));
  for (const [label, route] of [["Start a chat", "chat"], ["Open inbox", "inbox"],
    ["Browse knowledge", "knowledge"], ["Review actions", "actions"]]) {
    expect(nav.getByRole("link", { name: new RegExp(label) }).getAttribute("href")).toBe("/" + route);
  }
  expect((await screen.findByRole("link", { name: /Private proposal/ })).getAttribute("href")).toBe("/actions/a1");
  expect(screen.getByRole("link", { name: /Policy question/ }).getAttribute("href")).toBe("/chat/c1");
  expect(requests.mock.calls.map(([path]) => path).sort()).toEqual([approvals, conversations]);
  for (const [, init] of requests.mock.calls) {
    expect(init).toMatchObject({ method: "GET", credentials: "same-origin", cache: "no-store" });
  }
  const main = within(screen.getByRole("navigation", { name: "Main navigation" }));
  expect(main.getByRole("link", { name: "Overview" }).getAttribute("aria-current")).toBe("page");
  expect(main.queryByRole("link", { name: "Employees" })).toBeNull();
  fireEvent.click(nav.getByRole("link", { name: /Start a chat/ }));
  await screen.findByText("Start chat");
  expect(main.getByRole("link", { name: "Chat" }).getAttribute("aria-current")).toBe("page");
});

it("retries only the failed summary, hides diagnostics and reports empty responses", async () => {
  let failed = false;
  const requests = mount(path => {
    if (path === approvals && !failed) {
      failed = true;
      return new Response("private diagnostic", { status: 503 });
    }
    return page([]);
  });
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("Could not load pending approvals");
  expect(alert.textContent).not.toContain("private diagnostic");
  screen.getByText(/Start a chat to see/);
  fireEvent.click(within(alert).getByText("Retry"));
  await screen.findByText(/No proposals/);
  expect(requests.mock.calls.map(([path]) => path).sort()).toEqual([approvals, approvals, conversations]);
});

it("clears visible data and cancels outstanding summaries on logout", async () => {
  let finish!: (response: Response) => void;
  let signal: AbortSignal | null | undefined;
  mount((path, init) => {
    if (path === approvals) return page([action]);
    signal = init.signal;
    return new Promise(resolve => { finish = resolve; });
  });
  await screen.findByText("Private proposal");
  screen.getByText("Loading recent conversations…");
  fireEvent.click(screen.getByText("Sign out"));
  await waitFor(() => expect(signal?.aborted).toBe(true));
  await act(async () => finish(page([conversation])));
  await screen.findByText("Work email");
  expect(screen.queryByText("Private proposal")).toBeNull();
  expect(screen.queryByText("Policy question")).toBeNull();
  expect(localStorage.length + sessionStorage.length).toBe(0);
});
