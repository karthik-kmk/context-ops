import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { createIdentityFixture } from "../../../tests/fixtures/identity";
import { App } from "../../app/App";

const payload = { to: ["to@example.invalid"], cc: ["cc@example.invalid"], bcc: ["bcc@example.invalid"],
  subject: "Review me", body: "First line\n<img src=x>  last line" };
const version = { id: "v1", version_number: 1, payload_hash: "a".repeat(64), payload };
const action = {
  id: "a1", current_version: version, action_type: "SEND_EMAIL", origin: "MANUAL",
  provider: "GMAIL", sender_email: "from@example.invalid", status: "AWAITING_APPROVAL",
  expires_at: "2099-01-01T00:00:00Z", execution_id: null, outcome: null, approval: null,
};
const binding = { version_id: version.id, payload_hash: version.payload_hash };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const page = (items: unknown[], next_cursor: string | null = null) => json({ items, next_cursor });

function mount(path: string, handler: (path: string, options: RequestInit) => Response | Promise<Response>) {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  const writes: { path: string; method?: string; headers: Headers; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, options: RequestInit) => {
    const route = url.slice("/api/v1".length);
    if (route === "/auth/csrf") return json({ csrf_token: "test" });
    if (options.method !== "GET") writes.push({
      path: route, headers: new Headers(options.headers), method: options.method,
      body: options.body ? JSON.parse(String(options.body)) : undefined,
    });
    return handler(route, options);
  });
  render(<MemoryRouter initialEntries={[path]}><App authService={createIdentityFixture("employee").authService} /></MemoryRouter>);
  return writes;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("restores the exact proposal and submits only one confirmed decision for that version", async () => {
  let finish!: (response: Response) => void;
  let status = action.status;
  const writes = mount("/actions/a1", path => {
    if (path.endsWith("/approve")) return new Promise(resolve => { finish = resolve; });
    return json({ ...action, status });
  });
  await screen.findByText("Awaiting approval");
  for (const value of [action.sender_email, ...payload.to, ...payload.cc, ...payload.bcc, payload.subject]) screen.getByText(value);
  expect(screen.getByText(/First line/).textContent).toBe(payload.body);
  expect(document.querySelector("img")).toBeNull();
  fireEvent.click(screen.getByText("Approve"));
  expect(writes).toHaveLength(0);
  const button = screen.getByText("Confirm approval");
  fireEvent.click(button);
  fireEvent.click(button);
  await waitFor(() => expect(writes).toHaveLength(1));
  expect(writes[0]).toMatchObject({ path: "/actions/a1/approve", method: "POST", body: binding });
  expect(writes[0].headers.get("X-CSRF-Token")).toBe("test");
  status = "APPROVED";
  await act(async () => finish(json({ action_id: "a1", approved_version_id: "v1", status }, 202)));
  await screen.findByText("Approved");
  expect(screen.queryByText("Edit")).toBeNull();
  expect(screen.queryByText("Approve")).toBeNull();
});

it("refreshes on stale approval and requires a fresh confirmation", async () => {
  let current = version;
  const writes = mount("/actions/a1", path => {
    if (path.endsWith("/approve")) {
      current = { ...version, id: "v2", payload_hash: "b".repeat(64), version_number: 2, payload: { ...payload, body: "Changed" } };
      return json({}, 409);
    }
    if (path.endsWith("/reject")) return json({ ...action, current_version: current, status: "REJECTED" });
    return json({ ...action, current_version: current });
  });
  fireEvent.click(await screen.findByText("Approve"));
  fireEvent.click(screen.getByText("Confirm approval"));
  await screen.findByText("Changed");
  expect(screen.queryByText("Confirm approval")).toBeNull();
  expect(writes).toHaveLength(1);
  fireEvent.click(screen.getByText("Reject"));
  fireEvent.click(screen.getByText("Confirm rejection"));
  await waitFor(() => expect(writes[1]?.body).toEqual({ version_id: "v2", payload_hash: current.payload_hash }));
});

it("saves a replacement against the original version and requires review", async () => {
  let current = version;
  const writes = mount("/actions/a1", (_, options) => {
    if (options.method === "PATCH") current = {
      ...version, id: "v2", version_number: 2, payload_hash: "b".repeat(64), payload: { ...payload, body: "Revision" },
    };
    return json({ ...action, current_version: current });
  });
  fireEvent.click(await screen.findByText("Edit"));
  fireEvent.change(screen.getByLabelText("Body"), { target: { value: "Revision" } });
  fireEvent.click(screen.getByText("Save revision"));
  await screen.findByText("Revision");
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({ method: "PATCH", body: { expected_version_id: "v1", payload: current.payload } });
  expect(screen.queryByText("Confirm approval")).toBeNull();
});

it("offers only a read-only provider check for uncertain outcomes", async () => {
  const uncertain = { ...action, status: "UNCERTAIN" };
  const writes = mount("/actions/a1", path => json(uncertain, path.endsWith("/reconcile") ? 202 : 200));
  const button = await screen.findByText("Reconcile");
  expect(screen.queryByRole("button", { name: /resend|approve|cancel|edit|reject/i })).toBeNull();
  fireEvent.click(button);
  await screen.findByText("Read-only reconciliation requested.");
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({ path: "/actions/a1/reconcile", body: undefined });
});

it("pages summaries, opens full details and cancels eligible work without a body", async () => {
  let cancelled = false;
  const writes = mount("/actions", path => {
    if (path === "/actions") return page([], "opaque+");
    if (path === "/actions?cursor=opaque%2B") return page([{ ...action, current_version: { ...version, payload: { subject: payload.subject } } }]);
    if (path.endsWith("/cancel")) cancelled = true;
    return json(cancelled ? { ...action, status: "CANCELLED" } : action);
  });
  fireEvent.click(await screen.findByText("Next page"));
  fireEvent.click(await screen.findByText(payload.subject));
  fireEvent.click(await screen.findByText("Cancel action"));
  fireEvent.click(screen.getByText("Confirm cancellation"));
  await screen.findByText("Cancelled");
  expect(writes[0]).toMatchObject({ path: "/actions/a1/cancel", body: undefined });
  expect(screen.queryByText("Cancel action")).toBeNull();
});

it("reuses the manual proposal key only on an explicit retry of unchanged content", async () => {
  let attempts = 0;
  const writes = mount("/actions", (path, options) => {
    if (options.method === "POST") return ++attempts === 1 ? json({}, 503) : json(action, 201);
    return path === "/actions" ? page([]) : json(action);
  });
  fireEvent.click(await screen.findByText("New proposal"));
  fireEvent.change(screen.getByLabelText("Subject"), { target: { value: "Draft" } });
  fireEvent.click(screen.getByText("Create proposal"));
  await screen.findByText(/Save unconfirmed/);
  expect(writes).toHaveLength(1);
  fireEvent.click(screen.getByText("Create proposal"));
  await screen.findByText("Awaiting approval");
  const key = writes[0].headers.get("Idempotency-Key");
  expect(key).toBeTruthy();
  expect(writes[1].headers.get("Idempotency-Key")).toBe(key);
  expect(writes[0].body).toMatchObject({ action_type: "CREATE_EMAIL_DRAFT", payload: { subject: "Draft" } });
});

it("blocks decisions on expired proposals", async () => {
  const writes = mount("/actions/a1", () => json({ ...action, expires_at: "2020-01-01T00:00:00Z" }));
  await screen.findByText("Approval window closed.");
  expect(screen.queryByRole("button", { name: /approve|edit|reject/i })).toBeNull();
  expect(writes).toHaveLength(0);
});

it("polls active work until provider acceptance and then stops", async () => {
  vi.useFakeTimers();
  try {
    let reads = 0;
    await act(async () => {
      mount("/actions/a1", () => json(++reads === 1 ? { ...action, status: "EXECUTING" } : {
        ...action, status: "SUCCEEDED", outcome: {
          provider_message_id: "accepted-id", provider_thread_id: "thread", provider_draft_id: null,
          error_code: null, completed_at: "2026-01-01T00:00:00Z",
        },
      }));
    });
    screen.getByText("Executing");
    expect(screen.queryByText("Cancel action")).toBeNull();
    await act(async () => vi.advanceTimersByTimeAsync(5000));
    screen.getByText(/Recipient delivery is unconfirmed/);
    screen.getByText("Gmail message accepted-id");
    await act(async () => vi.advanceTimersByTimeAsync(15000));
    expect(reads).toBe(2);
  } finally {
    vi.useRealTimers();
  }
});

it("aborts pending detail reads at logout and ignores late private data", async () => {
  let resolve!: (response: Response) => void;
  let signal: AbortSignal | null | undefined;
  mount("/actions/a1", (_, options) => {
    signal = options.signal;
    return new Promise(finish => { resolve = finish; });
  });
  await waitFor(() => expect(signal).toBeTruthy());
  fireEvent.click(screen.getByText("Sign out"));
  await screen.findByText("Work email");
  expect(signal?.aborted).toBe(true);
  await act(async () => resolve(json(action)));
  expect(screen.queryByText(payload.subject)).toBeNull();
});

it("restores a chat approval and refreshes the execution after a decision", async () => {
  let rejected = false;
  const writes = mount("/chat/c", path => {
    if (path === "/conversations/c") return json({ id: "c", title: "Chat", mode: "AGENT",
      updated_at: "2026-01-01", active_execution_id: rejected ? null : "e" });
    if (path === "/executions/e") return json({ id: "e", status: rejected ? "COMPLETED" : "AWAITING_APPROVAL",
      generation_attempt: 0, cancel_requested: false, pending_action_id: rejected ? null : "a1" });
    if (path.startsWith("/actions/a1")) {
      if (path.endsWith("/reject")) rejected = true;
      return json({ ...action, execution_id: "e", status: rejected ? "REJECTED" : action.status });
    }
    return page([]);
  });
  fireEvent.click(await screen.findByText("Reject"));
  fireEvent.click(screen.getByText("Confirm rejection"));
  await waitFor(() => expect(screen.queryByText("Waiting for approval")).toBeNull());
  expect(writes[0]).toMatchObject({ path: "/actions/a1/reject", body: binding });
  await waitFor(() => expect(screen.queryByText("Stop")).toBeNull());
});
