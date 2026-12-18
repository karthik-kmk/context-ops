import { Fragment, useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { createIdentityHttp, isRecord, jsonResponse, noContent } from "../../shared/identityHttp";
import type { ProblemDetails } from "../../shared/apiResult";
import { useAuthSession } from "../auth/AuthSession";
import "./gmail.css";

export type Connection = {
  status: "CONNECTED" | "NOT_CONNECTED" | "DISCONNECTED" | "REAUTH_REQUIRED";
  provider_email: string | null;
  connection_id: string | null;
  connected_at: string | null;
};

const http = createIdentityHttp();
const nullable = (v: unknown) => v === null || typeof v === "string";
const connections = jsonResponse((v): v is { items: [Connection] } => {
  const item: unknown = isRecord(v) && Array.isArray(v.items) && v.items[0];
  return isRecord(item) && item.provider === "GMAIL" && nullable(item.provider_email)
    && nullable(item.connection_id) && nullable(item.connected_at)
    && ["CONNECTED", "NOT_CONNECTED", "DISCONNECTED", "REAUTH_REQUIRED"].some(s => s === item.status);
});

const authorization = jsonResponse((v): v is { authorization_url: string } => {
  if (!isRecord(v) || typeof v.authorization_url !== "string") return false;
  const url = new URL(v.authorization_url);
  return url.origin === "https://accounts.google.com" && url.pathname === "/o/oauth2/v2/auth"
    && !url.username && !url.password && !url.hash;
});

export const connect = (signal: AbortSignal) =>
  http.mutate("POST", "/integrations/gmail/connect", authorization, undefined, { signal });
export const disconnect = (signal: AbortSignal) =>
  http.mutate("DELETE", "/integrations/gmail", noContent, undefined, { signal });

export function failure(problem: ProblemDetails) {
  if (problem.status === 429) return "Gmail request limit reached. Try again later.";
  if (problem.status === 404) return "This email or thread is no longer available.";
  if (problem.code === "INVALID_MAIL_CURSOR") return "This page expired. Return to the first page.";
  if (problem.status === 422) return "Check your search or email reference.";
  return "Gmail is temporarily unavailable. Try again later.";
}

export function Reconnect() {
  return <p role="alert">Gmail access is unavailable. Connect your account to search and read email. <Link to="/integrations">Connect or reconnect Gmail</Link></p>;
}

export function Gmail({ children }: { children: (connection: Connection, reload: () => void) => ReactNode }) {
  const { handleSessionProblem } = useAuthSession();
  const [connection, setConnection] = useState<Connection>();
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  function reload() {
    setConnection(undefined);
    setError("");
    setRevision(n => n + 1);
  }
  useEffect(() => {
    let request: AbortController;
    async function check() {
      request?.abort();
      request = new AbortController();
      const { signal } = request;
      const result = await http.get("/integrations", connections, signal);
      if (signal.aborted) return;
      if (result.ok) {
        setConnection(result.data.items[0]);
        setError("");
      } else {
        setConnection(undefined);
        handleSessionProblem(result.problem);
        setError(failure(result.problem));
      }
    }
    function resume() {
      if (document.visibilityState === "visible") void check();
    }
    void check();
    document.addEventListener("visibilitychange", resume);
    window.addEventListener("pageshow", resume);
    return () => {
      request.abort();
      document.removeEventListener("visibilitychange", resume);
      window.removeEventListener("pageshow", resume);
    };
  }, [revision, handleSessionProblem]);
  if (error) return <div role="alert">{error} <button onClick={reload}>Retry</button></div>;
  if (!connection) return <p role="status">Checking Gmail connection…</p>;
  return <Fragment key={[connection.connection_id, connection.connected_at, connection.provider_email, connection.status].join(":")}>
    {children(connection, reload)}
  </Fragment>;
}
