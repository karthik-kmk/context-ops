import { useEffect, useRef, useState, type FormEvent } from "react";
import { useNavigate } from "react-router";
import { useAuthSession } from "../auth/AuthSession";
import { actions, operations, type Action, type Operation, type Payload } from "./api";

type Props = {
  action?: Action;
  close: () => void;
  refresh: (notice: string) => void;
};

function collect(form: HTMLFormElement, operation: Operation): Payload {
  const data = new FormData(form);
  const field = (name: string) => String(data.get(name) ?? "");
  const addresses = (name: string) => field(name).split(",").map(value => value.trim()).filter(Boolean);
  const payload: Payload = { to: addresses("to"), cc: addresses("cc"), subject: field("subject"), body: field("body") };
  if (operation !== "REPLY_TO_THREAD") payload.bcc = addresses("bcc");
  if (field("thread_id") || field("reply_to_message_id")) {
    payload.thread_id = field("thread_id");
    payload.reply_to_message_id = field("reply_to_message_id");
  }
  return payload;
}

export function Editor({ action, close, refresh }: Props) {
  const { handleSessionProblem } = useAuthSession();
  const navigate = useNavigate();
  const [operation, setOperation] = useState<Operation>(action?.action_type ?? "CREATE_EMAIL_DRAFT");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef<AbortController | null>(null);
  const retry = useRef<{ content: string; key: string } | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  const payload = action?.current_version.payload;
  const draft = operation === "CREATE_EMAIL_DRAFT";
  const reply = operation === "REPLY_TO_THREAD";

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending.current) return;
    const next = collect(event.currentTarget, operation);
    const recipients = [...next.to, ...next.cc, ...next.bcc ?? []];
    if (recipients.length > 20 || new Set(recipients.map(r => r.toLowerCase())).size !== recipients.length
      || (!draft && (!recipients.length || !next.subject.trim() || !next.body.trim()))) {
      return setError("Use up to 20 unique recipients. Sending and replying require a recipient, subject and body.");
    }
    if (!!next.thread_id !== !!next.reply_to_message_id) return setError("Provide both reply references.");
    const content = JSON.stringify([operation, next]);
    if (retry.current?.content !== content) retry.current = { content, key: crypto.randomUUID() };
    pending.current = new AbortController();
    const { signal } = pending.current;
    setBusy(true);
    setError("");
    const result = action ? await actions.edit(action, next, signal)
      : await actions.create(operation, next, retry.current.key, signal);
    if (signal.aborted) return;
    pending.current = null;
    setBusy(false);
    if (result.ok) {
      if (action) refresh("Revision saved. Review the new version before approval.");
      else void navigate("/actions/" + result.data.id);
      return;
    }
    const { problem } = result;
    if (handleSessionProblem(problem)) return;
    if (action && problem.status === 409) return refresh("The action changed. Review the latest version.");
    setError(problem.status === 422 ? "Check email addresses, subject and reply references."
      : problem.status === 409 ? "Check the Gmail connection and current action list before trying again."
      : "Save unconfirmed. Retry without changing the content or check the action list.");
  }

  return <form className="action-editor" onSubmit={event => void submit(event)}>
    <h2>{action ? "Edit proposal" : "New proposal"}</h2>
    <p>Saving creates a proposal for review. Gmail requires a separate approval.</p>
    <fieldset disabled={busy}>
      {!action && <label>Operation<select value={operation} onChange={event => setOperation(event.target.value as Operation)}>
        {Object.entries(operations).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select></label>}
      <small>Separate email addresses with commas. Maximum 20 recipients.</small>
      {(["to", "cc", "bcc"] as const).map(name => reply && name === "bcc" ? null :
        <label key={name}>{name.toUpperCase()}<input name={name} defaultValue={payload?.[name]?.join(", ")} /></label>)}
      {(draft || reply) && <>
        <label>Thread ID<input name="thread_id" maxLength={512} required={reply} defaultValue={payload?.thread_id} /></label>
        <label>Reply to message ID<input name="reply_to_message_id" maxLength={512} required={reply} defaultValue={payload?.reply_to_message_id} /></label>
        <small>For replies, match the original Gmail thread, message and subject.</small>
      </>}
      <label>Subject<input name="subject" maxLength={500} required={!draft} defaultValue={payload?.subject} /></label>
      <label>Body<textarea name="body" rows={7} maxLength={32000} required={!draft} defaultValue={payload?.body} /></label>
      <div className="action-bar">
        <button className="action-primary">{action ? "Save revision" : "Create proposal"}</button>
        <button type="button" onClick={close}>Discard</button>
      </div>
    </fieldset>
    {error && <div role="alert">{error}</div>}
  </form>;
}
