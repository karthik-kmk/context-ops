import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { Link, NavLink, useNavigate, useParams } from "react-router";
import { useAuthSession } from "../auth/AuthSession";
import { chat, type Conversation, type Execution, type Message, type Mode, type Page } from "./api";
import { Review } from "../actions/Review";
import { monitor, terminal } from "./monitor";
import { Messages } from "./Messages";
import "./chat.css";

function merge<T extends { id: string }>(page: Page<T>, old?: Page<T>, prepend = false) {
  const previous = old?.items ?? [];
  const items = prepend ? [...page.items, ...previous] : [...previous, ...page.items];
  return { ...page, items: Array.from(new Map(items.map(item => [item.id, item])).values()) };
}

function History() {
  const { handleSessionProblem } = useAuthSession();
  const [page, setPage] = useState<Page<Conversation>>();
  const [request, setRequest] = useState<{ cursor: string | null }>({ cursor: null });
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState(true);
  useEffect(() => {
    const controller = new AbortController();
    void chat.list(request.cursor, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      setBusy(false);
      if (result.ok) setPage(old => merge(result.data, old));
      else {
        handleSessionProblem(result.problem);
        setError(true);
      }
    });
    return () => controller.abort();
  }, [request, handleSessionProblem]);

  const date = (item: Conversation) => new Date(item.updated_at).toLocaleDateString(undefined, { dateStyle: "medium" });
  return <nav aria-label="Conversation history" className="chat-history">
    {!page?.items.length && !busy && !error && <p>No conversations yet.</p>}
    {page?.items.map((item, i, items) => <Fragment key={item.id}>
      {(!i || date(item) !== date(items[i - 1])) && <h2>{date(item)}</h2>}
      <NavLink className="nav-link" to={"/chat/" + item.id}>{item.title}</NavLink>
    </Fragment>)}
    {busy ? <span role="status">Loading history…</span> : (error || page?.next_cursor) &&
      <button onClick={() => {
        setBusy(true);
        setError(false);
        setRequest({ cursor: page?.next_cursor ?? null });
      }}>{error ? "Retry history" : "More conversations"}</button>}
  </nav>;
}

function Progress({ id, refresh, stop, busy }: {
  id: string; refresh: (outcome?: Execution) => void; stop: () => void; busy: boolean;
}) {
  const { handleSessionProblem } = useAuthSession();
  const [state, setState] = useState<Execution>();
  const [activity, setActivity] = useState("");
  const [decision, setDecision] = useState(0);
  const [retrying, setRetrying] = useState(false);
  useEffect(() => monitor(id, {
    state: setState, activity: setActivity, retrying: setRetrying, problem: handleSessionProblem, refresh,
  }), [id, handleSessionProblem, refresh, decision]);
  return <div className="chat-row">
    <div role="status">
      {retrying && "Reconnecting… "}
      {state?.status === "AWAITING_APPROVAL" ? "Waiting for approval" : state?.status.toLowerCase().replaceAll("_", " ") ?? "Checking progress…"}
      {state?.pending_action_id && <Link to={"/actions/" + encodeURIComponent(state.pending_action_id)}>Action {state.pending_action_id}</Link>}
      {activity && <div>{activity}</div>}
    </div>
    {state?.pending_action_id && state.status === "AWAITING_APPROVAL" &&
      <Review key={state.pending_action_id} id={state.pending_action_id} execution={id}
        onChange={() => { refresh(); setDecision(n => n + 1); }} />}
    <button disabled={busy || state?.cancel_requested || (state && terminal(state))} onClick={stop}>
      {state?.cancel_requested ? "Stop requested" : "Stop"}
    </button>
  </div>;
}

function Workspace({ id }: { id?: string }) {
  const navigate = useNavigate();
  const { handleSessionProblem } = useAuthSession();
  const [mode, setMode] = useState<Mode>("KNOWLEDGE");
  const [conversation, setConversation] = useState<Conversation>();
  const [messages, setMessages] = useState<Page<Message>>();
  const [revision, setRevision] = useState(0);
  const [loadFailed, setLoadFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [draft, setDraft] = useState("");
  const [collapsed, setCollapsed] = useState(false);
  const retry = useRef<{ content: string; key: string } | null>(null);
  const pending = useRef<AbortController | null>(null);
  const [notice, setNotice] = useState("");
  const refresh = useCallback((outcome?: Execution) => {
    if (outcome?.status === "FAILED") setNotice("Execution failed. You can send another message.");
    if (outcome?.status === "CANCELLED") setNotice("Execution cancelled.");
    setRevision(n => n + 1);
  }, []);
  const active = conversation?.active_execution_id;

  useEffect(() => () => pending.current?.abort(), []);
  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    const { signal } = controller;
    async function load(key: string) {
      const meta = await chat.get(key, signal);
      if (signal.aborted) return;
      const history = meta.ok ? await chat.history(key, null, signal) : meta;
      if (signal.aborted) return;
      if (meta.ok && history.ok) {
        setConversation(meta.data);
        setMessages(history.data);
        setLoadFailed(false);
      } else {
        if (!history.ok) handleSessionProblem(history.problem);
        setLoadFailed(true);
      }
    }
    void load(id);
    return () => controller.abort();
  }, [id, revision, handleSessionProblem]);

  async function run(operation: (signal: AbortSignal) => Promise<void>) {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setError("");
    try {
      await operation(controller.signal);
    } finally {
      pending.current = null;
      setBusy(false);
    }
  }

  function change(action: "rename" | "delete" | "create" | "stop") {
    const title = action === "rename" ? window.prompt("Conversation title", conversation?.title)?.trim() : "";
    if (action === "rename" && (!title || title.length > 200)) {
      if (title !== undefined) setError("Enter a title of 1–200 characters.");
      return;
    }
    if (action === "delete" && !window.confirm("Delete this conversation and stop eligible work?")) return;
    void run(async signal => {
      const result = action === "create" ? await chat.create(mode, signal)
        : action === "rename" ? await chat.rename(id!, title!, signal)
        : action === "stop" ? await chat.cancel(active!, signal)
        : await chat.remove(id!, signal);
      if (signal.aborted) return;
      if (!result.ok) {
        handleSessionProblem(result.problem);
        setError("Could not " + action + ". Please try again.");
      } else if (action === "create" && result.data) void navigate("/chat/" + result.data.id);
      else if (action === "delete") void navigate("/chat", { replace: true });
      else if (result.data && "status" in result.data) {
        if (!terminal(result.data)) setNotice("Stop requested. Work already dispatched may complete.");
        refresh(result.data);
      } else refresh();
    });
  }

  function send() {
    if (!id || active || !draft.trim() || loadFailed) return;
    void run(async signal => {
      if (retry.current?.content !== draft) retry.current = { content: draft, key: crypto.randomUUID() };
      const receipt = await chat.send(id, draft, retry.current.key, signal);
      if (signal.aborted) return;
      if (!receipt.ok) {
        handleSessionProblem(receipt.problem);
        setError(receipt.problem.code === "EXECUTION_ALREADY_ACTIVE" ? "A response is already in progress."
          : "Send unconfirmed. Retry with the same text or edit your message.");
        refresh();
        return;
      }
      setNotice("");
      retry.current = null;
      setDraft("");
      setConversation(old => old && { ...old, active_execution_id: receipt.data.execution_id });
      refresh();
    });
  }

  function older() {
    if (!id || !messages?.next_cursor) return;
    const cursor = messages.next_cursor;
    void run(async signal => {
      const page = await chat.history(id, cursor, signal);
      if (signal.aborted) return;
      if (page.ok) setMessages(old => old === messages ? merge(page.data, old, true) : old);
      else {
        handleSessionProblem(page.problem);
        setError("Could not load earlier messages. Try again.");
      }
    });
  }

  return <section className="chat">
    <div className="chat-row">
      <button aria-expanded={!collapsed} onClick={() => setCollapsed(!collapsed)}>History</button>
      <Link to="/chat">+ New chat</Link>
    </div>
    <div className="chat-layout">
      {!collapsed && <History key={revision} />}
      <div className="chat-thread">
        {!id ? <div className="chat-start">
          <h1>What can I help with?</h1>
          <p>Choose a mode for this conversation. You can switch modes by starting a new chat.</p>
          <fieldset disabled={busy}>
            <legend className="sr-only">Conversation mode</legend>
            {(["KNOWLEDGE", "AGENT"] as const).map(value => <label key={value}>
              <input type="radio" name="mode" checked={mode === value} onChange={() => setMode(value)} />
              {value === "KNOWLEDGE" ? "Knowledge · Ask about documents" : "Agent · Work with documents and Gmail"}
            </label>)}
          </fieldset>
          <button className="chat-primary" disabled={busy} onClick={() => change("create")}>Start chat</button>
        </div> : conversation && messages ? <>
          <header className="chat-row">
            <div><small>{conversation.mode}</small><h1>{conversation.title}</h1></div>
            <button disabled={busy} onClick={() => change("rename")}>Rename</button>
            <button disabled={busy} onClick={() => change("delete")}>Delete</button>
          </header>
          <Messages items={messages.items} older={messages.next_cursor &&
            <button disabled={busy} onClick={older}>Earlier messages</button>} />
          {active && <Progress key={active} id={active} refresh={refresh} busy={busy} stop={() => change("stop")} />}
          <form className="chat-row" onSubmit={e => { e.preventDefault(); send(); }}>
            <textarea aria-label="Message" value={draft} maxLength={8000} disabled={busy}
              placeholder="Write a message…" onChange={e => setDraft(e.target.value)}
              onKeyDown={e => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  send();
                }
              }} />
            <button className="chat-primary" disabled={busy || !!active || !draft.trim() || loadFailed}>Send</button>
          </form>
        </> : !loadFailed && <span role="status">Loading conversation…</span>}
        {loadFailed && <div role="alert">Could not refresh this conversation. <button onClick={() => refresh()}>Retry</button></div>}
        {notice && <div role="status">{notice}</div>}
        {error && <div role="alert">{error}</div>}
      </div>
    </div>
  </section>;
}

export default function Chat() {
  const { conversationId } = useParams();
  if (conversationId && !/^[\w-]+$/.test(conversationId)) return <Link to="/chat">Return to chat</Link>;
  return <Workspace key={conversationId} id={conversationId} />;
}
