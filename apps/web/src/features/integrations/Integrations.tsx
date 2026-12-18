import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useAuthSession } from "../auth/AuthSession";
import { Gmail, connect, disconnect, failure, type Connection } from "./Gmail";

const labels = {
  CONNECTED: "Connected", REAUTH_REQUIRED: "Reconnect required",
  DISCONNECTED: "Disconnected", NOT_CONNECTED: "Not connected",
};

function Controls({ connection, reload }: { connection: Connection; reload: () => void }) {
  const { handleSessionProblem } = useAuthSession();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  const linked = connection.status === "CONNECTED" || connection.status === "REAUTH_REQUIRED";

  async function change(remove: boolean) {
    if (pending.current) return;
    if (remove && !window.confirm("Disconnect Gmail? This removes local access and invalidates pending Gmail actions.")) return;
    if (!remove && window.location.hostname === "localhost") {
      setError("For local OAuth, sign in at http://127.0.0.1:5173 and open Integrations.");
      return;
    }
    pending.current = new AbortController();
    const { signal } = pending.current;
    setBusy(true);
    setError("");
    const result = remove ? await disconnect(signal) : await connect(signal);
    if (signal.aborted) return;
    if (result.ok) {
      if (result.data) window.location.assign(result.data.authorization_url);
      else reload();
      return;
    }
    handleSessionProblem(result.problem);
    setError(failure(result.problem));
    pending.current = null;
    setBusy(false);
  }

  return <section className="gmail-card">
    <h2>Gmail</h2>
    <p role="status">{labels[connection.status]}{linked && connection.provider_email && " · " + connection.provider_email}</p>
    <p>Search and read your mailbox. Preparing a reply in chat requires a separate approval before any Gmail write.</p>
    <div className="gmail-bar">
      <button className="gmail-primary" disabled={busy} onClick={() => void change(false)}>{linked ? "Reconnect Gmail" : "Connect Gmail"}</button>
      {linked && <button disabled={busy} onClick={() => void change(true)}>Disconnect</button>}
      {connection.status === "CONNECTED" && <Link to="/inbox">Open inbox</Link>}
    </div>
    {error && <p role="alert">{error} <button onClick={reload}>Check status</button></p>}
  </section>;
}

export default function Integrations() {
  const [params] = useSearchParams();
  return <div className="gmail">
    <h1>Integrations</h1>
    {params.get("provider") === "gmail" && params.get("result") === "failed" &&
      <p role="alert">Gmail authorization did not finish. Check your connection below.</p>}
    <Gmail>{(connection, reload) => <Controls connection={connection} reload={reload} />}</Gmail>
  </div>;
}
