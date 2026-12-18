import { createIdentityHttp, isRecord, jsonResponse, noContent } from "../../shared/identityHttp";

export type Mode = "KNOWLEDGE" | "AGENT";
export type Conversation = {
  id: string; title: string; mode: Mode; updated_at: string; active_execution_id: string | null;
};
type Citation = {
  citation_number: number; unavailable: boolean; document_id: string | null;
  gmail_message_id: string | null; gmail_thread_id: string | null; page_references: number[];
};
export type Message = {
  id: string; role: "USER" | "ASSISTANT"; content: string;
  status: "COMPLETED" | "REDACTED"; citations: Citation[];
};
export type Page<T> = { items: T[]; next_cursor: string | null };
const statuses = ["QUEUED", "RUNNING", "AWAITING_APPROVAL", "AWAITING_ACTION", "COMPLETED", "FAILED", "CANCELLED"] as const;
export type Execution = {
  id: string; status: typeof statuses[number]; pending_action_id: string | null;
  cancel_requested: boolean; generation_attempt: number;
};

const text = (v: unknown): v is string => typeof v === "string";
const optional = (v: unknown) => v === null || text(v);
const identifier = (v: unknown) => text(v) && /^[\w-]+$/.test(v);
function conversation(v: unknown): v is Conversation {
  return isRecord(v) && identifier(v.id) && text(v.title) && text(v.updated_at)
    && (v.mode === "KNOWLEDGE" || v.mode === "AGENT")
    && (v.active_execution_id === null || identifier(v.active_execution_id));
}
function citation(v: unknown): v is Citation {
  return isRecord(v) && Number.isInteger(v.citation_number) && typeof v.unavailable === "boolean"
    && optional(v.document_id) && optional(v.gmail_message_id) && optional(v.gmail_thread_id)
    && Array.isArray(v.page_references) && v.page_references.every(Number.isInteger);
}
function message(v: unknown): v is Message {
  return isRecord(v) && identifier(v.id) && text(v.content) && (v.role === "USER" || v.role === "ASSISTANT")
    && (v.status === "COMPLETED" || v.status === "REDACTED")
    && Array.isArray(v.citations) && v.citations.every(citation);
}
function page<T>(check: (v: unknown) => v is T) {
  return jsonResponse((v): v is Page<T> => isRecord(v) && optional(v.next_cursor)
    && Array.isArray(v.items) && v.items.every(check));
}
function execution(id: string) {
  return (response: Response) => {
    if (response.status !== 200 && response.status !== 202) throw Error();
    return jsonResponse((v): v is Execution => isRecord(v) && v.id === id
      && statuses.some(s => v.status === s) && optional(v.pending_action_id)
      && Number.isInteger(v.generation_attempt) && typeof v.cancel_requested === "boolean", response.status)(response);
  };
}

const http = createIdentityHttp();
const root = "/conversations";
const cursor = (value: string | null) => value ? "?cursor=" + encodeURIComponent(value) : "";
export const chat = {
  recent: (signal: AbortSignal) => http.get(root + "?limit=3", page(conversation), signal),
  list: (after: string | null, signal: AbortSignal) => http.get(root + cursor(after), page(conversation), signal),
  get: (id: string, signal: AbortSignal) => http.get(root + "/" + id, jsonResponse(conversation), signal),
  create: (mode: Mode, signal: AbortSignal) =>
    http.mutate("POST", root, jsonResponse(conversation, 201), { mode }, { signal }),
  rename: (id: string, title: string, signal: AbortSignal) =>
    http.mutate("PATCH", root + "/" + id, jsonResponse(conversation), { title }, { signal }),
  remove: (id: string, signal: AbortSignal) =>
    http.mutate("DELETE", root + "/" + id, noContent, undefined, { signal }),
  history: (id: string, after: string | null, signal: AbortSignal) =>
    http.get(root + "/" + id + "/messages" + cursor(after), page(message), signal),
  send: (id: string, content: string, client_message_id: string, signal: AbortSignal) =>
    http.mutate("POST", root + "/" + id + "/messages",
      jsonResponse((v): v is { execution_id: string } => isRecord(v)
        && v.conversation_id === id && identifier(v.execution_id), 202), { content, client_message_id }, { signal }),
  snapshot: (id: string, signal: AbortSignal) => http.get("/executions/" + id, execution(id), signal),
  cancel: (id: string, signal: AbortSignal) =>
    http.mutate("POST", "/executions/" + id + "/cancel", execution(id), undefined, { signal }),
  events: (id: string, lastEventId: string, signal: AbortSignal) =>
    http.get("/executions/" + id + "/events", async response => {
      if (!response.body || !response.headers.get("content-type")?.startsWith("text/event-stream")) throw Error();
      return response.body.getReader();
    }, signal, "text/event-stream", lastEventId),
};
