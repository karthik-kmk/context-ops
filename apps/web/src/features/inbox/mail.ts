import { createIdentityHttp, isRecord, jsonResponse } from "../../shared/identityHttp";

export type Address = { name: string; email: string };
export type Summary = {
  id: string; thread_id: string; sender: Address | null; subject: string; snippet: string;
  received_at: string; is_unread: boolean; has_attachments: boolean;
};
export type Message = Summary & {
  recipients: Record<"to" | "cc" | "bcc", Address[]>;
  body_text: string; body_truncated: boolean;
  attachments: { filename: string; mime_type: string; size: number }[];
};
export type List = { items: Summary[]; next_cursor: string | null };
export type Thread = { id: string; subject: string; messages: Message[]; truncated: boolean; next_cursor: string | null };
export const folders = { INBOX: "Inbox", SENT: "Sent", UNREAD: "Unread", ALL: "All" };
export type Filter = { folder: keyof typeof folders; q: string };

const text = (v: unknown): v is string => typeof v === "string";
export const mailId = (v: unknown): v is string => text(v) && /^[A-Za-z0-9_~-]{1,512}$/.test(v);
const cursor = (v: unknown) => v === null || text(v);
function address(v: unknown): v is Address {
  return isRecord(v) && text(v.name) && text(v.email);
}
function summary(v: unknown): v is Summary {
  return isRecord(v) && mailId(v.id) && mailId(v.thread_id) && (v.sender === null || address(v.sender))
    && text(v.subject) && text(v.snippet) && text(v.received_at) && Number.isFinite(Date.parse(v.received_at))
    && typeof v.is_unread === "boolean" && typeof v.has_attachments === "boolean";
}
function message(v: unknown): v is Message {
  if (!isRecord(v)) return false;
  const r = v.recipients;
  return isRecord(r) && [r.to, r.cc, r.bcc].every(list => Array.isArray(list) && list.every(address))
    && text(v.body_text) && typeof v.body_truncated === "boolean" && Array.isArray(v.attachments)
    && v.attachments.every(a => isRecord(a) && text(a.filename) && text(a.mime_type) && Number.isInteger(a.size)) && summary(v);
}

const http = createIdentityHttp();
export function list(filter: Filter, after: string | null, signal: AbortSignal) {
  const params = new URLSearchParams(filter);
  if (after) params.set("cursor", after);
  return http.get("/mail/messages?" + params, jsonResponse((v): v is List =>
    isRecord(v) && Array.isArray(v.items) && v.items.every(summary) && cursor(v.next_cursor)), signal);
}

export function thread(id: string, before: string | null, signal: AbortSignal) {
  const suffix = before ? "?cursor=" + encodeURIComponent(before) : "";
  return http.get("/mail/threads/" + id + suffix, jsonResponse((v): v is Thread =>
    isRecord(v) && v.id === id && text(v.subject) && typeof v.truncated === "boolean"
    && cursor(v.next_cursor) && Array.isArray(v.messages)
    && v.messages.every(m => message(m) && m.thread_id === id)), signal);
}

export function detail(id: string, threadId: string, signal: AbortSignal) {
  return http.get("/mail/messages/" + id, jsonResponse((v): v is Message =>
    message(v) && v.id === id && v.thread_id === threadId), signal);
}
