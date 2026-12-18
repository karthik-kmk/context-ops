import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { createIdentityFixture } from "../../../tests/fixtures/identity";
import { App } from "../../app/App";
import { monitor } from "./monitor";

const conversation = { id: "c", mode: "AGENT", title: "Planning", updated_at: "2026-01-01", active_execution_id: null };
const running = { id: "e", status: "RUNNING", cancel_requested: false, pending_action_id: null, generation_attempt: 1 };
const page = (items: unknown[], next_cursor: string | null = null) => ({ items, next_cursor });
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });
const stream = (data: string | ReadableStream) => new Response(data, { headers: { "Content-Type": "text/event-stream" } });
function frame(sequence: number, event = "tool.started", id = "e") {
  return "id: cursor" + sequence + "\nevent: " + event + "\ndata: " + JSON.stringify({
    sequence_number: sequence, execution_id: id, generation_attempt: 1, tool_name: "gmail_search", secret: "private argument",
  }) + "\n\n";
}

function mount(route: string, handler: (path: string, init: RequestInit) => Response, guest = false) {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal("fetch", vi.fn((url: string, init: RequestInit) => {
    const path = url.slice("/api/v1".length);
    if (path === "/auth/csrf") return json({ csrf_token: "csrf" });
    return handler(path, init);
  }));
  render(<MemoryRouter initialEntries={[route]}>
    <App authService={createIdentityFixture(guest ? undefined : "employee").authService} />
  </MemoryRouter>);
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("protects deep links", async () => {
  mount("/chat/c", () => json({}), true);
  await screen.findByText("Work email");
  expect(fetch).not.toHaveBeenCalled();
});

it("pages history and creates an immutable Agent chat, renames and deletes it", async () => {
  const writes: unknown[] = [];
  let current = conversation;
  mount("/chat", (path, init) => {
    if (init.method !== "GET") writes.push([init.method, path, init.body, new Headers(init.headers).get("X-CSRF-Token")]);
    if (init.method === "POST") return json(current, 201);
    if (init.method === "DELETE") return new Response(null, { status: 204 });
    if (init.method === "PATCH") current = { ...current, title: "Updated" };
    if (path === "/conversations") return json(page([current], "more"));
    if (path === "/conversations?cursor=more") return json(page([{ ...current, id: "b", title: "Earlier" }]));
    return json(path.endsWith("/messages") ? page([]) : current);
  });
  fireEvent.click(await screen.findByText("More conversations"));
  await screen.findByText("Earlier");
  fireEvent.click(screen.getByLabelText(/Agent ·/));
  fireEvent.click(screen.getByText("Start chat"));
  await screen.findByRole("heading", { name: "Planning" });
  expect(screen.queryByRole("radio")).toBeNull();
  vi.spyOn(window, "prompt").mockReturnValue("Updated");
  fireEvent.click(screen.getByText("Rename"));
  await screen.findByRole("heading", { name: "Updated" });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  fireEvent.click(screen.getByText("Delete"));
  await screen.findByText("Start chat");
  expect(writes).toEqual([
    ["POST", "/conversations", JSON.stringify({ mode: "AGENT" }), "csrf"],
    ["PATCH", "/conversations/c", JSON.stringify({ title: "Updated" }), "csrf"],
    ["DELETE", "/conversations/c", undefined, "csrf"],
  ]);
});

it("reuses a submission UUID and reads the final answer and safe citations from history", async () => {
  const bodies: string[] = [];
  let done = false;
  const citation = { page_references: [2], document_id: "doc", gmail_message_id: null, gmail_thread_id: null, unavailable: false };
  mount("/chat/c", (path, init) => {
    if (init.method === "POST") {
      bodies.push(String(init.body));
      return bodies.length === 1 ? json({}, 503) : json({ execution_id: "e", conversation_id: "c" }, 202);
    }
    if (path === "/executions/e/events") {
      done = true;
      return stream(frame(1, "message.completed") + frame(2, "execution.completed"));
    }
    if (path === "/executions/e") return json(done ? { ...running, status: "COMPLETED" } : running);
    if (path === "/conversations") return json(page([]));
    if (path.endsWith("/messages")) return json(page(done ? [{
      id: "answer", role: "ASSISTANT", content: "**Final** <img src=x>", status: "COMPLETED",
      citations: [
        { ...citation, citation_number: 1 },
        { ...citation, citation_number: 2, document_id: null, gmail_message_id: "abc" },
        { ...citation, citation_number: 3, unavailable: true, document_id: "hidden" },
      ],
    }] : []));
    return json({ ...conversation, active_execution_id: bodies.length === 2 && !done ? "e" : null });
  });
  const box = await screen.findByLabelText("Message");
  fireEvent.change(box, { target: { value: "Question" } });
  fireEvent.click(screen.getByText("Send"));
  fireEvent.submit(box.closest("form")!);
  await screen.findByText(/Send unconfirmed/);
  expect(bodies).toHaveLength(1);
  fireEvent.click(screen.getByText("Send"));
  expect((await screen.findByText("Final")).tagName).toBe("STRONG");
  expect(fetch).toHaveBeenCalledWith("/api/v1/executions/e/events", expect.anything());
  expect(bodies).toHaveLength(2);
  expect(bodies[0]).toEqual(bodies[1]);
  expect(JSON.parse(bodies[0]).client_message_id).toBeTruthy();
  expect(screen.getByText(/Document · p. 2/).getAttribute("href")).toBe("/knowledge/doc");
  screen.getByText(/Gmail message abc/);
  screen.getByText(/Source unavailable/);
  expect(document.querySelector("img")).toBeNull();
});

it("restores approval wait, blocks another send and stops only on request", async () => {
  let stopped = false;
  mount("/chat/c", path => {
    if (path === "/executions/e/cancel") stopped = true;
    if (path.startsWith("/executions")) return json({
      ...running, status: stopped ? "CANCELLED" : "AWAITING_APPROVAL", pending_action_id: "action-id",
    });
    if (path === "/conversations/c") return json({ ...conversation, active_execution_id: stopped ? null : "e" });
    return json(page([]));
  });
  await screen.findByText("Waiting for approval");
  screen.getByText("Action action-id");
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Second" } });
  expect((screen.getByText("Send") as HTMLButtonElement).disabled).toBe(true);
  expect(stopped).toBe(false);
  fireEvent.click(screen.getByText("Stop"));
  await screen.findByText("Execution cancelled.");
  await waitFor(() => expect(screen.queryByText("Stop")).toBeNull());
});

it("ignores unrelated events and aborts the live stream on logout without cancellation", async () => {
  let signal: AbortSignal | null | undefined;
  let cancelled = false;
  mount("/chat/c", (path, init) => {
    if (path.endsWith("/cancel")) cancelled = true;
    if (path.endsWith("/events")) {
      signal = init.signal;
      return stream(new ReadableStream({ start(controller) {
        controller.enqueue(new TextEncoder().encode(frame(1, "tool.failed", "other") + frame(1)));
      } }));
    }
    if (path === "/executions/e") return json(running);
    return json(path === "/conversations/c" ? { ...conversation, active_execution_id: "e" } : page([]));
  });
  await screen.findByText("gmail_search · started");
  expect(screen.queryByText(/private argument/)).toBeNull();
  fireEvent.click(screen.getByText("Sign out"));
  await screen.findByText("Work email");
  expect(signal?.aborted).toBe(true);
  expect(cancelled).toBe(false);
  expect(screen.queryByText(/gmail_search/)).toBeNull();
});

it("reconnects with the opaque cursor, skips duplicates and snapshots on resync", async () => {
  vi.useFakeTimers();
  const cursors: (string | null)[] = [];
  const activity = vi.fn();
  const state = vi.fn();
  const refresh = vi.fn();
  vi.stubGlobal("fetch", (url: string, init: RequestInit) => {
    if (!url.endsWith("/events")) return json(running);
    cursors.push(new Headers(init.headers).get("Last-Event-ID"));
    return stream(cursors.length === 1 ? frame(1) : cursors.length === 2
      ? frame(1) + frame(2, "tool.completed") + frame(3, "stream.resync_required") : "");
  });
  const close = monitor("e", { activity, state, refresh, retrying: vi.fn(), problem: () => false });
  await vi.advanceTimersByTimeAsync(5100);
  close();
  expect(cursors.slice(0, 3)).toEqual([null, "cursor1", null]);
  expect(activity.mock.calls.flat().filter(Boolean)).toEqual(["gmail_search · started", "gmail_search · completed"]);
  expect(refresh).toHaveBeenCalledOnce();
  expect(state.mock.calls.length).toBeGreaterThanOrEqual(3);
});
