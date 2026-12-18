import { createIdentityHttp, isRecord, jsonResponse } from "../../shared/identityHttp";

export const operations = {
  CREATE_EMAIL_DRAFT: "Create Gmail draft",
  SEND_EMAIL: "Send email",
  REPLY_TO_THREAD: "Reply to thread",
};
export type Operation = keyof typeof operations;
export type Payload = {
  to: string[]; cc: string[]; bcc?: string[]; subject: string; body: string;
  thread_id?: string; reply_to_message_id?: string;
};
export const statuses = {
  PROPOSED: "Proposed", AWAITING_APPROVAL: "Awaiting approval", APPROVED: "Approved",
  EXECUTING: "Executing", SUCCEEDED: "Succeeded", FAILED: "Failed", UNCERTAIN: "Uncertain",
  REJECTED: "Rejected", EXPIRED: "Expired", CANCELLED: "Cancelled",
};
export type Status = keyof typeof statuses;
export const active = (status: Status) =>
  ["PROPOSED", "AWAITING_APPROVAL", "APPROVED", "EXECUTING", "UNCERTAIN"].includes(status);

export type Summary = {
  id: string; action_type: Operation; status: Status; origin: "MANUAL" | "AGENT";
  current_version: { payload: { subject: string }; version_number: number };
};
export type Action = Summary & {
  sender_email: string | null; expires_at: string; execution_id: string | null;
  current_version: { id: string; payload_hash: string; payload: Payload };
  approval: { decision: "APPROVED" | "REJECTED"; decided_at: string } | null;
  outcome: {
    provider_message_id: string | null; provider_thread_id: string | null;
    provider_draft_id: string | null; error_code: string | null; completed_at: string | null;
  } | null;
};
export type Page = { items: Summary[]; next_cursor: string | null };
export type Command = "approve" | "reject" | "cancel" | "reconcile";

const text = (v: unknown): v is string => typeof v === "string";
const nullable = (v: unknown) => v === null || text(v);
export const identifier = (v: unknown): v is string => text(v) && /^[\w-]{1,128}$/.test(v);
const addresses = (v: unknown) => Array.isArray(v) && v.every(text);
function summary(v: unknown): v is Summary {
  return isRecord(v) && identifier(v.id) && text(v.action_type) && Object.hasOwn(operations, v.action_type)
    && text(v.status) && Object.hasOwn(statuses, v.status) && (v.origin === "MANUAL" || v.origin === "AGENT")
    && isRecord(v.current_version) && Number.isInteger(v.current_version.version_number)
    && isRecord(v.current_version.payload) && text(v.current_version.payload.subject);
}

function validPayload(v: unknown, operation: unknown) {
  if (!isRecord(v) || !addresses(v.to) || !addresses(v.cc) || !text(v.body) || !text(v.subject)) return false;
  const reply = operation === "REPLY_TO_THREAD";
  if (reply ? v.bcc !== undefined : !addresses(v.bcc)) return false;
  if (!Object.keys(v).every(k => ["to", "cc", "bcc", "subject", "body", "thread_id", "reply_to_message_id"].includes(k))) return false;
  if (!reply && v.thread_id === undefined && v.reply_to_message_id === undefined) return true;
  return operation !== "SEND_EMAIL" && [v.thread_id, v.reply_to_message_id].every(id =>
    text(id) && /^[a-zA-Z0-9_~-]{1,512}$/.test(id));
}

function detail(v: unknown): v is Action {
  if (!isRecord(v) || !isRecord(v.current_version)) return false;
  const { current_version: version, approval, outcome } = v;
  return v.provider === "GMAIL" && nullable(v.sender_email) && nullable(v.execution_id)
    && text(v.expires_at) && Number.isFinite(Date.parse(v.expires_at))
    && identifier(version.id) && text(version.payload_hash) && /^[0-9a-f]{64}$/.test(version.payload_hash)
    && validPayload(version.payload, v.action_type)
    && (approval === null || (isRecord(approval) && (approval.decision === "APPROVED" || approval.decision === "REJECTED")
      && text(approval.decided_at)))
    && (outcome === null || (isRecord(outcome) && [outcome.provider_message_id, outcome.provider_thread_id,
      outcome.provider_draft_id, outcome.error_code, outcome.completed_at].every(nullable)))
    && summary(v);
}

const http = createIdentityHttp();
const root = "/actions";
const path = (id: string) => root + "/" + id;
const response = (id: string, status = 200) =>
  jsonResponse((v): v is Action => detail(v) && v.id === id, status);

const actionPage = jsonResponse((v): v is Page => isRecord(v) && Array.isArray(v.items)
  && v.items.every(summary) && nullable(v.next_cursor));

export const actions = {
  pending: (signal: AbortSignal) =>
    http.get(root + "?status=AWAITING_APPROVAL&limit=3", actionPage, signal),
  list(cursor: string | null, signal: AbortSignal) {
    return http.get(root + (cursor ? "?cursor=" + encodeURIComponent(cursor) : ""),
      actionPage, signal);
  },
  get: (id: string, signal: AbortSignal) => http.get(path(id), response(id), signal),
  create: (action_type: Operation, payload: Payload, idempotencyKey: string, signal: AbortSignal) =>
    http.mutate("POST", root, jsonResponse(detail, 201), { action_type, payload }, { signal, idempotencyKey }),
  edit: (action: Action, payload: Payload, signal: AbortSignal) =>
    http.mutate("PATCH", path(action.id), response(action.id),
      { expected_version_id: action.current_version.id, payload }, { signal }),
  command(action: Action, command: Command, signal: AbortSignal) {
    const url = path(action.id) + "/" + command;
    const { id: version_id, payload_hash } = action.current_version;
    if (command === "approve") {
      return http.mutate("POST", url, jsonResponse((v): v is { approved_version_id: string } =>
        isRecord(v) && v.action_id === action.id && v.approved_version_id === version_id, 202),
      { version_id, payload_hash }, { signal });
    }
    return http.mutate("POST", url, response(action.id, command === "reconcile" ? 202 : 200),
      command === "reject" ? { version_id, payload_hash } : undefined, { signal });
  },
};
