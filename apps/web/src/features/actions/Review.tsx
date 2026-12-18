import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { useAuthSession } from "../auth/AuthSession";
import { actions, active, identifier, operations, statuses, type Action, type Command } from "./api";
import { Editor } from "./Editor";
import { Resource } from "./Resource";
import "./actions.css";

function Outcome({ action }: { action: Action }) {
  const { status, approval, outcome } = action;
  return <div className="action-outcome" role="status">
    {approval && <div>{approval.decision} · {new Date(approval.decided_at).toLocaleString()}</div>}
    {status === "UNCERTAIN" && <div>Gmail may have processed this action. Do not resend. Reconciliation only checks provider records.</div>}
    {status === "SUCCEEDED" && <div>{action.action_type === "CREATE_EMAIL_DRAFT"
      ? "Gmail confirmed draft creation." : "Gmail accepted the message. Recipient delivery is unconfirmed."}</div>}
    {status === "FAILED" && <div>Execution failed.</div>}
    {status === "EXPIRED" && <div>The approval window closed.</div>}
    {status === "APPROVED" && <div>Awaiting execution. Gmail acceptance is unconfirmed.</div>}
    {status === "EXECUTING" && <div>Execution in progress…</div>}
    {outcome?.error_code && <div>Error code {outcome.error_code}</div>}
    {outcome?.provider_message_id && <div>Gmail message {outcome.provider_message_id}</div>}
    {outcome?.provider_thread_id && <div>Gmail thread {outcome.provider_thread_id}</div>}
    {outcome?.provider_draft_id && <div>Gmail draft {outcome.provider_draft_id}</div>}
    {outcome?.completed_at && <div>Attempt ended {new Date(outcome.completed_at).toLocaleString()}</div>}
  </div>;
}

function Preview({ action }: { action: Action }) {
  const { current_version: version } = action;
  const { payload } = version;
  return <>
    <div className="action-bar">
      <h2>{operations[action.action_type]}</h2>
      <span className="action-status">{statuses[action.status]}</span>
    </div>
    <small>{action.origin} · Version {version.version_number} · Approval expires {new Date(action.expires_at).toLocaleString()}</small>
    <dl>
      <dt>From</dt><dd>{action.sender_email || "Sender unavailable"}</dd>
      {(["to", "cc", "bcc"] as const).map(name => payload[name] && <div className="action-field" key={name}>
        <dt>{name.toUpperCase()}</dt><dd>{payload[name].join(", ") || "—"}</dd>
      </div>)}
      {payload.thread_id && <>
        <dt>Thread ID</dt><dd>{payload.thread_id}</dd>
        <dt>Reply to</dt><dd>{payload.reply_to_message_id}</dd>
      </>}
      <dt>Subject</dt><dd>{payload.subject || <em>Empty</em>}</dd>
      <dt>Body</dt><dd>{payload.body || <em>Empty</em>}</dd>
    </dl>
    <details><summary>Version ID and payload hash</summary>
      <div>{version.id}</div><code>{version.payload_hash}</code>
    </details>
    <Outcome action={action} />
  </>;
}

const confirmation = {
  approve: "Confirm approval", reject: "Confirm rejection", cancel: "Confirm cancellation",
};

type Controls = {
  action: Action; pause: (paused: boolean) => void; refresh: (message: string) => void;
};

function Decision({ action, pause, refresh }: Controls) {
  const { handleSessionProblem } = useAuthSession();
  const [editing, setEditing] = useState(false);
  const [confirm, setConfirm] = useState<Exclude<Command, "reconcile">>();
  const [busy, setBusy] = useState(false);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  const awaiting = action.status === "AWAITING_APPROVAL";
  const expiry = Date.parse(action.expires_at);
  const [expired, setExpired] = useState(() => expiry <= Date.now());
  useEffect(() => {
    if (!awaiting || expired) return;
    const remaining = expiry - Date.now();
    // Real approvals expire within 24 hours. Avoid overflowing the browser timer.
    if (remaining > 2_147_483_647) return;
    const timer = window.setTimeout(() => setExpired(true), Math.max(0, remaining));
    return () => window.clearTimeout(timer);
  }, [awaiting, expiry, expired]);
  const cancellable = !action.outcome && ["PROPOSED", "AWAITING_APPROVAL", "APPROVED"].includes(action.status);

  async function execute(command: Command) {
    if (pending.current) return;
    if ((command === "approve" || command === "reject") && Date.parse(action.expires_at) <= Date.now()) {
      return refresh("Approval window closed. Checking current status.");
    }
    pending.current = new AbortController();
    const { signal } = pending.current;
    pause(true);
    setBusy(true);
    const result = await actions.command(action, command, signal);
    if (signal.aborted) return;
    if (!result.ok) {
      if (handleSessionProblem(result.problem)) return;
      refresh(result.problem.status === 409 ? "Action changed or unavailable. Review the current version before deciding again."
        : "Request unconfirmed. Check the current status before trying again.");
      return;
    }
    refresh(command === "reconcile" ? "Read-only reconciliation requested." : "Decision recorded. Checking current status.");
  }

  if (editing && expired) return <div role="alert">Approval window closed. <button onClick={() => refresh("")}>Refresh</button></div>;
  if (editing) return <Editor action={action} close={() => { setEditing(false); pause(false); }} refresh={refresh} />;
  if (confirm && (!expired || confirm === "cancel" || busy)) return <fieldset className="action-confirm" disabled={busy}>
    <legend>{confirmation[confirm]} · Version {action.current_version.version_number}</legend>
    {confirm === "approve" && <p>Authorize Gmail to perform “{operations[action.action_type]}” from {action.sender_email} with exactly the content above.</p>}
    <div className="action-bar">
      <button className="action-primary" onClick={() => void execute(confirm)}>{busy ? "Submitting…" : confirmation[confirm]}</button>
      <button onClick={() => setConfirm(undefined)}>Go back</button>
    </div>
  </fieldset>;
  return <div className="action-bar">
    {awaiting && (expired ? <span>Approval window closed.</span> : <>
      <button className="action-primary" disabled={!action.sender_email} onClick={() => setConfirm("approve")}>Approve</button>
      <button onClick={() => setConfirm("reject")}>Reject</button>
      <button onClick={() => { pause(true); setEditing(true); }}>Edit</button>
    </>)}
    {cancellable && <button onClick={() => setConfirm("cancel")}>Cancel action</button>}
    {action.status === "UNCERTAIN" && <button disabled={busy} onClick={() => void execute("reconcile")}>Reconcile</button>}
    <button onClick={() => refresh("")} disabled={busy}>Refresh</button>
  </div>;
}

const polling = (action: Action) => active(action.status);

export function Review({ id, execution, onChange }: { id: string; execution?: string; onChange?: () => void }) {
  const [revision, setRevision] = useState(0);
  const [paused, setPaused] = useState(false);
  const [notice, setNotice] = useState("");
  const load = useCallback((signal: AbortSignal) => actions.get(id, signal), [id]);
  function refresh(message: string) {
    setPaused(false);
    setNotice(message);
    setRevision(n => n + 1);
    if (message) onChange?.();
  }
  if (!identifier(id)) return <p role="alert">Invalid action reference.</p>;
  return <section className="actions action-card" aria-label="Action review">
    {execution && <Link to={"/actions/" + id}>Open action details</Link>}
    {notice && <p role="status">{notice}</p>}
    <Resource key={revision} load={load} active={polling} paused={paused}>{action => {
      if (execution && action.execution_id !== execution) return <p role="alert">Action unavailable for this chat.</p>;
      const version = action.current_version;
      return <>
        <Preview action={action} />
        <Decision key={[version.id, version.payload_hash, action.status, action.sender_email].join(":")}
          action={action} pause={setPaused} refresh={refresh} />
      </>;
    }}</Resource>
  </section>;
}
