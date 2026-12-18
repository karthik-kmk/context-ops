import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";
import { useAuthSession } from "../auth/AuthSession";
import { chat } from "../chat/api";

export function Shortcut({ threadId, messageId }: { threadId: string; messageId?: string }) {
  const navigate = useNavigate();
  const { handleSessionProblem } = useAuthSession();
  const [prompt, setPrompt] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [unconfirmed, setUnconfirmed] = useState("");
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);

  async function submit() {
    if (pending.current || !prompt?.trim() || unconfirmed) return;
    pending.current = new AbortController();
    const { signal } = pending.current;
    setBusy(true);
    setError("");
    const created = await chat.create("AGENT", signal);
    if (signal.aborted) return;
    if (!created.ok) {
      handleSessionProblem(created.problem);
      setError("Could not confirm chat creation. Check chat history before trying again.");
    } else {
      const id = created.data.id;
      const receipt = await chat.send(id, prompt, crypto.randomUUID(), signal);
      if (signal.aborted) return;
      if (receipt.ok) {
        void navigate("/chat/" + id);
        return;
      }
      handleSessionProblem(receipt.problem);
      setUnconfirmed(id);
    }
    pending.current = null;
    setBusy(false);
  }

  const reference = messageId ? "message " + messageId : "thread " + threadId;
  if (unconfirmed) return <p role="alert">Submission unconfirmed. <Link to={"/chat/" + unconfirmed}>Check Agent chat</Link></p>;
  if (prompt === undefined) return <div className="gmail-bar">
    <button onClick={() => setPrompt("Read Gmail thread " + threadId + " and summarize the discussion and next steps.")}>Summarize thread</button>
    <button onClick={() => setPrompt("Read Gmail " + reference + " and answer my question: ")}>Ask about email</button>
    <button onClick={() => setPrompt("Read Gmail " + reference + " and suggest a reply here in chat. Do not create a draft or send email.")}>Prepare reply</button>
  </div>;
  return <form onSubmit={e => { e.preventDefault(); void submit(); }}>
    <label>Agent prompt<textarea disabled={busy} maxLength={8000} rows={4} value={prompt} onChange={e => setPrompt(e.target.value)} /></label>
    <div className="gmail-bar">
      <button className="gmail-primary" disabled={busy || !prompt.trim()}>Send to Agent chat</button>
      <button type="button" disabled={busy} onClick={() => { setPrompt(undefined); setError(""); }}>Cancel</button>
    </div>
    {error && <p role="alert">{error}</p>}
  </form>;
}
