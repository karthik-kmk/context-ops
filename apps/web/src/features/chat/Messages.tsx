import { Fragment, useEffect, useRef } from "react";
import { Link } from "react-router";
import type { Message } from "./api";

// Render a limited Markdown vocabulary as React text nodes. No HTML or remote embeds.
function inline(line: string) {
  return line.split(/(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)/g).map((part, index) => {
    if (index % 2 === 0) return part;
    if (part.startsWith("**")) return <strong key={index}>{part.slice(2, -2)}</strong>;
    if (part.startsWith("*")) return <em key={index}>{part.slice(1, -1)}</em>;
    return <code key={index}>{part.slice(1, -1)}</code>;
  });
}

function Markdown({ content }: { content: string }) {
  return content.split(/^```[^\n]*$/gm).map((block, index) => index % 2
    ? <pre key={index}><code>{block}</code></pre>
    : <Fragment key={index}>{block.split("\n").map((line, i) => {
      if (/^#{1,6} /.test(line)) return <h3 key={i}>{inline(line.replace(/^#+ /, ""))}</h3>;
      if (/^[-*] /.test(line)) return <ul key={i}><li>{inline(line.slice(2))}</li></ul>;
      return <div key={i}>{inline(line)}{!line && <br />}</div>;
    })}</Fragment>);
}

function Sources({ citations }: Pick<Message, "citations">) {
  return <div className="chat-sources">{citations.map(c => {
    const gmail = c.gmail_message_id ?? c.gmail_thread_id;
    return <span key={c.citation_number}>[{c.citation_number}] {" "}
      {c.unavailable ? "Source unavailable" : c.document_id
        ? <Link to={"/knowledge/" + encodeURIComponent(c.document_id)}>
          Document {c.page_references.length ? "· p. " + c.page_references.join(", ") : ""}
        </Link>
        : gmail ? "Gmail " + (c.gmail_message_id ? "message " : "thread ") + gmail : "Source unavailable"}
    </span>;
  })}</div>;
}

export function Messages({ items, older }: { items: Message[]; older: React.ReactNode }) {
  const log = useRef<HTMLDivElement>(null);
  const last = items.at(-1)?.id;
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [last]);
  return <div className="chat-log" role="region" aria-label="Messages" tabIndex={0} ref={log}>
    {older}
    {!items.length && <p>Send a message to start this conversation.</p>}
    {items.map(m => <article key={m.id} className={m.role === "USER" ? "chat-user" : ""}>
      <small>{m.role === "USER" ? "You" : "ContextOps"}</small>
      {m.status === "REDACTED" ? "Message unavailable" : m.role === "USER" ? m.content
        : <><Markdown content={m.content} /><Sources citations={m.citations} /></>}
    </article>)}
  </div>;
}
