import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { createIdentityFixture } from "../../../tests/fixtures/identity";
import { App } from "../../app/App";
import { connect } from "../integrations/Gmail";

const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
const problem = (status: number, code: string) => new Response(JSON.stringify({ code, detail: "private diagnostic" }), {
  status, headers: { "Content-Type": "application/problem+json" },
});
const connected = (status = "CONNECTED") => json({ items: [{
  provider: "GMAIL", status, connection_id: "connection", connected_at: null, provider_email: "user@example.invalid",
}] });
const mail = {
  id: "m1", thread_id: "t1", subject: "Project", sender: { name: "Alex", email: "alex@example.invalid" },
  is_unread: true, has_attachments: true, received_at: "2026-02-01T10:00:00Z", snippet: "First line",
  recipients: { to: [{ name: "Test", email: "recipient@example.invalid" }], cc: [], bcc: [] },
  body_text: "<img src=x onerror=bad>", body_html: "<img src='https://example.invalid'>", body_truncated: true,
  attachments: [{ filename: "notes.pdf", mime_type: "application/pdf", size: 145 }],
};
const page = (items: unknown[], next_cursor: string | null = null) => json({ items, next_cursor });
const thread = () => json({
  id: "t1", subject: "Project", next_cursor: null, truncated: false,
  messages: [{ ...mail, id: "m2", body_text: "Later", received_at: "2026-02-02T10:00:00Z" }, mail],
});
type Handler = (path: string, init: RequestInit) => Response | Promise<Response> | undefined;
function mount(path: string, handler: Handler) {
  vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
  const requests = vi.fn((url: string, options: RequestInit) => {
    const route = url.slice("/api/v1".length);
    if (route === "/auth/csrf") return json({ csrf_token: "test" });
    return handler(route, options) ?? (route === "/integrations" ? connected() : page([]));
  });
  vi.stubGlobal("fetch", requests);
  render(<MemoryRouter initialEntries={[path]}><App authService={createIdentityFixture("employee").authService} /></MemoryRouter>);
  return requests;
}
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("accepts only Google consent URLs and uses the authenticated CSRF client", async () => {
  const fetcher = vi.fn((url: string, init: RequestInit) => init.method === "GET" && url.endsWith("/csrf")
    ? json({ csrf_token: "test" }) : json({ authorization_url: destination }));
  let destination = "https://accounts.google.com.evil.invalid/o/oauth2/v2/auth";
  vi.stubGlobal("fetch", fetcher);
  expect((await connect(new AbortController().signal)).ok).toBe(false);
  destination = "https://accounts.google.com/o/oauth2/v2/auth?state=fixture";
  expect((await connect(new AbortController().signal)).ok).toBe(true);
  const [path, init] = fetcher.mock.calls[1];
  expect(path).toBe("/api/v1/integrations/gmail/connect");
  expect(init).toMatchObject({ method: "POST", credentials: "same-origin" });
  expect(new Headers(init.headers).get("X-CSRF-Token")).toBe("test");
});

it("rechecks OAuth return, confirms disconnect once and clears the address", async () => {
  let removals = 0;
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
  mount("/integrations?provider=gmail&result=failed", (path, init) => {
    if (path === "/integrations") return connected(removals ? "DISCONNECTED" : "CONNECTED");
    if (path === "/integrations/gmail" && init.method === "DELETE" && new Headers(init.headers).get("X-CSRF-Token") === "test") {
      removals++;
      return new Response(null, { status: 204 });
    }
  });
  await screen.findByText(/authorization did not finish/);
  fireEvent.click(await screen.findByText("Disconnect"));
  expect(removals).toBe(0);
  fireEvent.click(screen.getByText("Disconnect"));
  await screen.findByText("Disconnected");
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(removals).toBe(1);
  expect(screen.queryByText(/user@example/)).toBeNull();
});

it("blocks disconnected reads and hides provider diagnostics", async () => {
  let first = true;
  const requests = mount("/inbox", () => {
    if (!first) return connected("REAUTH_REQUIRED");
    first = false;
    return problem(503, "GMAIL_UNAVAILABLE");
  });
  fireEvent.click(await screen.findByText("Retry"));
  await screen.findByText("Connect or reconnect Gmail");
  expect(screen.queryByText(/private diagnostic/)).toBeNull();
  expect(requests.mock.calls.every(([url]) => url.endsWith("/integrations"))).toBe(true);
});

it("ignores a stale folder, searches, resets expired pages and handles rate limits", async () => {
  let resolve!: (value: Response) => void;
  let signal: AbortSignal | null | undefined;
  mount("/inbox", (path, options) => {
    if (path.includes("folder=INBOX")) {
      signal = options.signal;
      return new Promise<Response>(finish => { resolve = finish; });
    }
    if (path.includes("cursor=opaque%2B")) return problem(400, "INVALID_MAIL_CURSOR");
    if (path.includes("folder=SENT&q=from%3Aalex")) return page([mail], "opaque+");
    if (path.includes("folder=UNREAD")) return problem(429, "GMAIL_RATE_LIMITED");
  });
  await waitFor(() => expect(signal).toBeTruthy());
  fireEvent.click(screen.getByRole("button", { name: "Sent" }));
  await screen.findByText("No messages found.");
  expect(signal?.aborted).toBe(true);
  await act(async () => resolve(page([{ ...mail, subject: "Stale" }])));
  fireEvent.change(screen.getByLabelText("Search Gmail"), { target: { value: "from:alex" } });
  fireEvent.click(screen.getByText("Search"));
  fireEvent.click(await screen.findByText("Next page"));
  fireEvent.click(await screen.findByText("First page"));
  await screen.findByText("Project");
  expect(screen.queryByText("Stale")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Unread" }));
  await screen.findByText(/limit reached/);
  expect(screen.queryByText("Project")).toBeNull();
});

it("orders safe text, opens a message and hands only the edited prompt to Agent", async () => {
  const writes: [string, string][] = [];
  const conversation = { id: "c", title: "Chat title", mode: "AGENT", updated_at: "2026-01-01", active_execution_id: null };
  mount("/inbox", (path, init) => {
    if (path.startsWith("/mail/messages?")) return page([mail]);
    if (path === "/mail/threads/t1") return thread();
    if (path === "/mail/messages/m1") return json(mail);
    if (init.method === "POST") {
      writes.push([path, String(init.body)]);
      return path === "/conversations" ? json(conversation, 201) : json({ conversation_id: "c", execution_id: "e" }, 202);
    }
    if (path === "/conversations/c") return json(conversation);
  });
  fireEvent.click(await screen.findByText("Project"));
  await screen.findByText("Later");
  const articles = screen.getAllByRole("article");
  within(articles[0]).getByText(mail.body_text);
  within(articles[0]).getByText(/notes.pdf/);
  within(articles[0]).getByText(/recipient@example/);
  expect(document.querySelector("img, a[download]")).toBeNull();
  fireEvent.click(screen.getByText("Summarize thread"));
  expect((screen.getByLabelText("Agent prompt") as HTMLTextAreaElement).value).toContain("thread t1");
  fireEvent.click(screen.getByText("Cancel"));
  fireEvent.click(screen.getAllByText("Open message")[0]);
  fireEvent.click(await screen.findByText("Prepare reply"));
  const editor = screen.getByLabelText("Agent prompt") as HTMLTextAreaElement;
  expect(editor.value).toContain("message m1");
  expect(writes).toHaveLength(0);
  fireEvent.change(editor, { target: { value: "Read Gmail message m1 and suggest a reply." } });
  fireEvent.click(screen.getByText("Send to Agent chat"));
  await screen.findByRole("heading", { name: "Chat title" });
  expect(writes.map(([path]) => path)).toEqual(["/conversations", "/conversations/c/messages"]);
  expect(JSON.parse(writes[0][1])).toEqual({ mode: "AGENT" });
  expect(JSON.parse(writes[1][1])).toEqual({ content: editor.value, client_message_id: expect.any(String) });
});

it("aborts a pending thread on navigation and removes private data at sign-out", async () => {
  let finish!: (value: Response) => void;
  let signal: AbortSignal | null | undefined;
  mount("/inbox/t1", (path, init) => {
    if (path === "/mail/threads/t1") {
      signal = init.signal;
      return new Promise<Response>(resolve => { finish = resolve; });
    }
    if (path.startsWith("/mail/messages?")) return page([{ ...mail, thread_id: "t2" }]);
    if (path === "/mail/threads/t2") return json({
      id: "t2", subject: "Second", truncated: false, next_cursor: null, messages: [{ ...mail, thread_id: "t2" }],
    });
  });
  fireEvent.click(await screen.findByText("Project"));
  await screen.findByText("Second");
  expect(signal?.aborted).toBe(true);
  await act(async () => finish(thread()));
  expect(screen.queryByText("Later")).toBeNull();
  fireEvent.click(screen.getByText("Sign out"));
  await screen.findByText("Work email");
  expect(screen.queryByText(mail.body_text)).toBeNull();
  expect(screen.queryByText("Project")).toBeNull();
});
