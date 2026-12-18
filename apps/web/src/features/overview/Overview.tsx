import { useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { WorkspaceIcon } from "../../components/WorkspaceIcon";
import type { ApiResult } from "../../shared/apiResult";
import { actions, operations } from "../actions/api";
import { useAuthSession } from "../auth/AuthSession";
import { chat } from "../chat/api";
import "./overview.css";

const shortcuts = [
  ["chat", "Start a chat", "Ask about documents or work with Gmail."],
  ["inbox", "Open inbox", "Search Gmail and read a thread."],
  ["knowledge", "Browse knowledge", "Find company and private documents."],
  ["actions", "Review actions", "Check proposals and execution outcomes."],
] as const;

type PanelProps<T> = {
  title: string;
  empty: string;
  load: (signal: AbortSignal) => Promise<ApiResult<{ items: T[] }>>;
  children: (item: T) => ReactNode;
};

function Panel<T extends { id: string }>({ title, empty, load, children }: PanelProps<T>) {
  const { handleSessionProblem } = useAuthSession();
  const [items, setItems] = useState<T[] | null>();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void load(signal).then(result => {
      if (signal.aborted) return;
      if (result.ok) setItems(result.data.items);
      else if (!handleSessionProblem(result.problem)) setItems(null);
    });
    return () => controller.abort();
  }, [attempt, handleSessionProblem, load]);

  return <section className="overview-panel" aria-label={title}>
    <h2>{title}</h2>
    {items === undefined ? <p role="status">Loading {title.toLowerCase()}…</p>
      : items === null ? <div role="alert">Could not load {title.toLowerCase()}.{" "}
        <button onClick={() => { setItems(undefined); setAttempt(n => n + 1); }}>Retry</button>
      </div>
      : items.length === 0 ? <p role="status">{empty}</p>
      : <ul>{items.map(item => <li key={item.id}>{children(item)}</li>)}</ul>}
  </section>;
}

export function Overview() {
  return <div className="overview">
    <h1>Overview</h1>
    <nav className="overview-links" aria-label="Quick links">
      {shortcuts.map(([route, title, description]) =>
        <Link key={route} to={"/" + route}>
          <WorkspaceIcon name={route} />
          <span><strong>{title}</strong><span>{description}</span></span>
          <WorkspaceIcon name="arrow" />
        </Link>)}
    </nav>
    <div className="overview-panels">
      <Panel title="Pending approvals" empty="No proposals are waiting for your approval." load={actions.pending}>
        {item => <Link to={"/actions/" + item.id}>
          <strong>{item.current_version.payload.subject || "(No subject)"}</strong>
          <span>{operations[item.action_type]} · Version {item.current_version.version_number}</span>
        </Link>}
      </Panel>
      <Panel title="Recent conversations" empty="Start a chat to see your conversations here." load={chat.recent}>
        {item => <Link to={"/chat/" + item.id}>
          <strong>{item.title}</strong>
          <span>{item.mode === "AGENT" ? "Agent" : "Knowledge"}{item.active_execution_id && " · In progress"}</span>
        </Link>}
      </Panel>
    </div>
  </div>;
}
