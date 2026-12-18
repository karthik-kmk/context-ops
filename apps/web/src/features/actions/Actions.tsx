import { useCallback, useState } from "react";
import { Link, useParams } from "react-router";
import { actions, active, operations, statuses, type Page } from "./api";
import { Editor } from "./Editor";
import { Resource } from "./Resource";
import { Review } from "./Review";

const polling = (page: Page) => page.items.some(item => active(item.status));

function List() {
  const [stack, setStack] = useState<string[]>([]);
  const [revision, setRevision] = useState(0);
  const [creating, setCreating] = useState(false);
  const cursor = stack.at(-1) ?? null;
  const load = useCallback((signal: AbortSignal) => actions.list(cursor, signal), [cursor]);
  if (creating) return <Editor close={() => setCreating(false)} refresh={() => setCreating(false)} />;
  return <>
    <div className="action-bar">
      <button className="action-primary" onClick={() => setCreating(true)}>New proposal</button>
      <button onClick={() => setRevision(n => n + 1)}>Refresh</button>
      {cursor && <button onClick={() => setStack(stack.slice(0, -1))}>Previous page</button>}
    </div>
    <Resource key={revision + ":" + stack.length} load={load} active={polling}>{page => <>
      {!page.items.length && <p>No actions yet. Create a proposal or ask Agent chat to prepare one.</p>}
      {page.items.map(item => <Link className="action-row" key={item.id} to={"/actions/" + item.id}>
        <div>
          <small>{operations[item.action_type]} · {item.origin} · Version {item.current_version.version_number}</small>
          <div>{item.current_version.payload.subject || "(No subject)"}</div>
        </div>
        <span className="action-status">{statuses[item.status]}</span>
      </Link>)}
      {page.next_cursor && <button onClick={() => setStack([...stack, page.next_cursor!])}>Next page</button>}
    </>}</Resource>
  </>;
}

export default function Actions() {
  const { actionId } = useParams();
  return <div className="actions">
    <h1>Actions</h1>
    {actionId ? <>
      <Link to="/actions">All actions</Link>
      <Review key={actionId} id={actionId} />
    </> : <List />}
  </div>;
}
