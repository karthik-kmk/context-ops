import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router";
import type { ApiResult, ProblemDetails } from "../../shared/apiResult";
import { useAuthSession } from "../auth/AuthSession";
import { Gmail, Reconnect, failure } from "../integrations/Gmail";
import { detail, folders, list, mailId, thread, type Address, type Filter, type Message, type Summary, type Thread } from "./mail";
import { Shortcut } from "./Shortcut";
import "./inbox.css";

type Access = { lost: () => void };
type Read<T> = (cursor: string | null, signal: AbortSignal) => Promise<ApiResult<T>>;

function Page<T>({ read, cursor, lost, reset, children }: Access & {
  read: Read<T>; cursor: string | null; reset: () => void; children: (value: T) => ReactNode;
}) {
  const { handleSessionProblem } = useAuthSession();
  const [result, setResult] = useState<ApiResult<T>>();
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void read(cursor, signal).then(response => {
      if (signal.aborted) return;
      if (!response.ok) {
        if (handleSessionProblem(response.problem)) return;
        if (response.problem.status === 409) return lost();
      }
      setResult(response);
    });
    return () => controller.abort();
  }, [read, cursor, handleSessionProblem, lost, revision]);

  function retry(problem: ProblemDetails) {
    if (cursor && problem.code === "INVALID_MAIL_CURSOR") return reset();
    setResult(undefined);
    setRevision(n => n + 1);
  }

  if (!result) return <p role="status">Loading mail…</p>;
  if (!result.ok) return <div role="alert">{failure(result.problem)}{" "}
    <button onClick={() => retry(result.problem)}>{result.problem.code === "INVALID_MAIL_CURSOR" ? "First page" : "Retry"}</button>
  </div>;
  return children(result.data);
}

function Pages<T extends { next_cursor: string | null }>({ read, lost, children, isThread = false }: Access & {
  read: Read<T>; children: (data: T) => ReactNode; isThread?: boolean;
}) {
  const [stack, setStack] = useState<string[]>([]);
  const cursor = stack.at(-1) ?? null;
  return <Page key={stack.length} read={read} cursor={cursor} reset={() => setStack([])} lost={lost}>
    {data => <>
      {children(data)}
      <div className="gmail-bar">
        {cursor && <button onClick={() => setStack(stack.slice(0, -1))}>{isThread ? "Newer messages" : "Previous page"}</button>}
        {data.next_cursor && <button onClick={() => setStack([...stack, data.next_cursor!])}>{isThread ? "Older messages" : "Next page"}</button>}
      </div>
    </>}
  </Page>;
}

function address(person: Address | null) {
  if (!person) return "Unknown sender";
  return person.name ? person.name + " <" + person.email + ">" : person.email;
}

function Timestamp({ value }: { value: string }) {
  return <time dateTime={value}>{new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}</time>;
}

function Letter({ item }: { item: Message }) {
  return <article>
    <strong>{address(item.sender)}</strong>
    <Timestamp value={item.received_at} />
    {(["to", "cc", "bcc"] as const).map(field => item.recipients[field].length > 0 &&
      <div className="mail-meta" key={field}>{field.toUpperCase()} · {item.recipients[field].map(address).join(", ")}</div>)}
    <div className="mail-body">{item.body_text || "No plain text available."}</div>
    {item.body_truncated && <small>Message truncated by the provider.</small>}
    {item.attachments.map((file, index) => <div className="mail-file" key={index}>
      {file.filename || "Attachment"} · {file.mime_type} · {file.size.toLocaleString()} bytes
    </div>)}
  </article>;
}

function Reader({ threadId, lost }: Access & { threadId: string }) {
  const [messageId, setMessageId] = useState<string>();
  const readThread = useCallback<Read<Thread>>((cursor, signal) =>
    thread(threadId, cursor, signal), [threadId]);
  const readMessage = useCallback<Read<Message>>((_, signal) =>
    detail(messageId!, threadId, signal), [messageId, threadId]);
  if (!mailId(threadId)) return <p role="alert">Invalid thread reference.</p>;
  if (messageId) return <>
    <button onClick={() => setMessageId(undefined)}>Back to thread</button>
    <Page key={messageId} lost={lost} read={readMessage} cursor={null} reset={() => setMessageId(undefined)}>
      {message => <>
        <h2>{message.subject || "(No subject)"}</h2>
        <Shortcut threadId={threadId} messageId={messageId} />
        <Letter item={message} />
      </>}
    </Page>
  </>;
  return <Pages read={readThread} lost={lost} isThread>{data => <>
    <h2>{data.subject || "(No subject)"}</h2>
    <Shortcut threadId={threadId} />
    {!data.messages.length && <p>No messages available.</p>}
    {[...data.messages].sort((a, b) => Date.parse(a.received_at) - Date.parse(b.received_at)).map(item =>
      <section key={item.id}>
        <Letter item={item} />
        <button onClick={() => setMessageId(item.id)}>Open message</button>
      </section>)}
    {data.truncated && <p>Showing part of this thread.</p>}
  </>}</Pages>;
}

function Row({ item, selected }: { item: Summary; selected: boolean }) {
  return <Link className="mail-row" to={"/inbox/" + item.thread_id} aria-current={selected ? "page" : undefined}>
    <span>{item.is_unread && <b>Unread · </b>}{item.sender?.name || item.sender?.email || "Unknown sender"}</span>
    <strong>{item.subject || "(No subject)"}</strong>
    <span>{item.snippet}</span>
    <Timestamp value={item.received_at} />
    {item.has_attachments && <small>Attachments</small>}
  </Link>;
}

function Mailbox() {
  const { threadId } = useParams();
  const navigate = useNavigate();
  const [filter, setFilter] = useState<Filter>({ folder: "INBOX", q: "" });
  const [searchId, setSearchId] = useState(0);
  const [query, setQuery] = useState("");
  const [unavailable, setUnavailable] = useState(false);
  const lost = useCallback(() => setUnavailable(true), []);
  const read = useCallback((cursor: string | null, signal: AbortSignal) => list(filter, cursor, signal), [filter]);
  function apply(folder: Filter["folder"]) {
    setSearchId(n => n + 1);
    setFilter({ folder, q: query.trim() });
    if (threadId) void navigate("/inbox");
  }
  if (unavailable) return <Reconnect />;
  return <>
    <form className="gmail-bar mail-search" onSubmit={e => { e.preventDefault(); apply(filter.folder); }}>
      <input type="search" aria-label="Search Gmail" placeholder="Search Gmail" maxLength={4096}
        value={query} onChange={e => setQuery(e.target.value)} />
      <button className="gmail-primary">Search</button>
    </form>
    <div className="gmail-bar" role="group" aria-label="Folders">
      {(Object.keys(folders) as Filter["folder"][]).map(folder =>
        <button key={folder} aria-pressed={folder === filter.folder} onClick={() => apply(folder)}>{folders[folder]}</button>)}
    </div>
    <div className="mail-panes">
      <nav aria-label="Messages" className="mail-list">
        <Pages key={searchId} read={read} lost={lost}>{data =>
          data.items.length ? data.items.map(item => <Row key={item.id} item={item} selected={item.thread_id === threadId} />)
            : <p role="status">No messages found.</p>}
        </Pages>
      </nav>
      <section className="mail-reader" aria-label="Reading pane" tabIndex={0}>
        {threadId ? <Reader key={threadId} threadId={threadId} lost={lost} /> : <p>Choose a message to read the thread.</p>}
      </section>
    </div>
  </>;
}

export default function Inbox() {
  return <div className="gmail inbox">
    <h1>Inbox</h1>
    <Gmail>{connection => connection.status === "CONNECTED" ? <Mailbox /> : <Reconnect />}</Gmail>
  </div>;
}
