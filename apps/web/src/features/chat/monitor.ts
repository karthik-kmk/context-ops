import type { ProblemDetails } from "../../shared/apiResult";
import { isRecord } from "../../shared/identityHttp";
import { chat, type Execution } from "./api";

export const terminal = (state: Execution) => ["COMPLETED", "FAILED", "CANCELLED"].includes(state.status);

async function* frames(reader: ReadableStreamDefaultReader<Uint8Array>) {
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const chunk = await reader.read();
      if (chunk.done) return;
      buffer += decoder.decode(chunk.value, { stream: true });
      const parts = buffer.split(/\r?\n\r?\n/);
      buffer = parts.pop()!;
      for (const part of parts) {
        const field = (name: string) => part.split(/\r?\n/).find(line => line.startsWith(name + ":"))?.slice(name.length + 1).trim();
        const data = field("data");
        if (data) yield { cursor: field("id"), event: field("event"), data: JSON.parse(data) as unknown };
      }
      if (buffer.length > 65536) throw Error();
    }
  } finally {
    await reader.cancel().catch(() => undefined);
  }
}

type Listener = {
  state: (state: Execution) => void;
  activity: (label: string) => void;
  retrying: (value: boolean) => void;
  problem: (problem: ProblemDetails) => boolean;
  refresh: (outcome?: Execution) => void;
};

export function monitor(id: string, listener: Listener) {
  const controller = new AbortController();
  const { signal } = controller;
  let timer: number | undefined;
  let cursor = "";
  let sequence = 0;
  let attempt = -1;

  function resync() {
    cursor = "";
    sequence = 0;
    listener.activity("");
    listener.refresh();
  }

  async function connect() {
    const snapshot = await chat.snapshot(id, signal);
    if (signal.aborted) return;
    if (!snapshot.ok) {
      if (listener.problem(snapshot.problem)) return;
      if (snapshot.problem.status === 404) return listener.refresh();
      return schedule(true);
    }
    const state = snapshot.data;
    listener.state(state);
    if (terminal(state)) return listener.refresh(state);
    if (state.generation_attempt > attempt) listener.activity("");
    attempt = state.generation_attempt;
    if (state.status === "AWAITING_APPROVAL") {
      listener.retrying(false);
      listener.activity("");
      return schedule(false, 8000);
    }
    const result = await chat.events(id, cursor, signal);
    if (signal.aborted) return;
    if (!result.ok) {
      if (listener.problem(result.problem)) return;
      if (result.problem.status === 400) resync();
      return schedule(true);
    }
    listener.retrying(false);
    try {
      for await (const { cursor: next, event, data } of frames(result.data)) {
        if (signal.aborted) return;
        if (!isRecord(data) || data.execution_id !== id) continue;
        const n = data.sequence_number;
        if (event === "stream.resync_required" || !next || typeof n !== "number" || n > sequence + 1) {
          resync();
          return schedule(false, 1000);
        }
        if (n <= sequence) continue;
        sequence = n;
        cursor = next;
        if (typeof data.generation_attempt !== "number" || data.generation_attempt < attempt) continue;
        attempt = data.generation_attempt;
        if (event && /^tool\.(started|completed|failed)$/.test(event)
          && typeof data.tool_name === "string" && /^[\w.-]{1,100}$/.test(data.tool_name)) {
          listener.activity(data.tool_name + " · " + event.slice(5));
        }
        if (event === "retrieval.completed") listener.activity("Search complete");
        if (event === "execution.started" && state.status === "QUEUED") listener.state({ ...state, status: "RUNNING" });
        if (event && /^execution\.(awaiting_approval|awaiting_action|resumed|completed|failed|cancelled)$/.test(event)) {
          // Recheck the authoritative state before showing transitions or action references.
          return schedule(false, 0);
        }
      }
    } catch {
      // An incomplete frame is replayed from the last fully consumed cursor.
    }
    schedule(true);
  }

  function schedule(retrying: boolean, delay = 1500 + Math.random() * 2500) {
    if (signal.aborted) return;
    listener.retrying(retrying);
    timer = window.setTimeout(() => void connect(), delay);
  }
  void connect();
  return () => {
    controller.abort();
    window.clearTimeout(timer);
  };
}
