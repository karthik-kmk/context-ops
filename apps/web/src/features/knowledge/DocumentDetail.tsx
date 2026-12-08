import { useCallback, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";

import { DocumentDialog, useDocumentAction } from "./DocumentDialog";
import { canManageDocument, canReadDocument, documentError, ingesting, statusLabel } from "./documentService";
import type { DocumentRecord } from "./documentService";
import { DocumentPager, formatDate } from "./Knowledge";
import type { KnowledgeProps } from "./Knowledge";
import { useDocumentRead } from "./useDocumentRead";

const pollDetail = (item: DocumentRecord) => ingesting(item.latest_version?.status);
const jobLabels = { retry: "Retry ingestion", reindex: "Reindex" };

export function DocumentDetail({ id, service, user, onSessionProblem }: KnowledgeProps & { id: string }) {
  const [revision, setRevision] = useState(0);
  const [accepted, setAccepted] = useState<string | null>(null);
  const request = useCallback((signal: AbortSignal) => service.get(id, signal), [service, id]);
  const result = useDocumentRead(request, revision, onSessionProblem, pollDetail);

  return <section className="knowledge">
    <Link className="knowledge-back" to="/knowledge"><span aria-hidden="true">← </span>Knowledge Library</Link>
    {accepted && <p role="status">{accepted}</p>}
    {!result && <p role="status">Loading document…</p>}
    {result && !result.ok && <div>
      <h1>Document unavailable</h1>
      <p className="knowledge-error" role="alert">{documentError(result.problem, "Document could not be loaded.")}</p>
      {result.problem.status !== 404 && <button type="button" className="knowledge-button"
        onClick={() => setRevision((value) => value + 1)}>Retry document</button>}
    </div>}
    {result?.ok && (canReadDocument(user, result.data)
      ? <DocumentContent id={id} document={result.data} service={service} user={user} onSessionProblem={onSessionProblem}
        refresh={(message) => { setAccepted(message); setRevision((value) => value + 1); }}
        clearAccepted={() => setAccepted(null)} />
      : <><h1>Document unavailable</h1><p role="alert">This document is unavailable.</p></>)}
  </section>;
}

function DocumentContent({ id, document, service, user, onSessionProblem, refresh, clearAccepted }: KnowledgeProps & {
  id: string; document: DocumentRecord; refresh: (message: string) => void; clearAccepted: () => void;
}) {
  const navigate = useNavigate();
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [notice, setNotice] = useState<{ error: boolean; text: string } | null>(null);
  const [cursors, setCursors] = useState<(string | undefined)[]>([undefined]);
  const [historyRevision, setHistoryRevision] = useState(0);
  const keys = useRef<Partial<Record<"retry" | "reindex", string>>>({});
  const { pending, run } = useDocumentAction(onSessionProblem);
  const cursor = cursors.at(-1);
  const requestVersions = useCallback((signal: AbortSignal) =>
    service.versions(id, { limit: 5, cursor }, signal), [service, id, cursor]);
  const canManage = canManageDocument(user, document);
  const active = document.active_version;
  const latest = document.latest_version;
  const historyKey = `${historyRevision}:${active?.id}:${latest?.id}:${latest?.status}`;
  const history = useDocumentRead(requestVersions, historyKey, onSessionProblem);
  const next = history?.ok && history.data.has_more ? history.data.next_cursor : null;
  const activeIngestion = ingesting(latest?.status);

  async function download(version?: string) {
    setNotice(null);
    const result = await run((signal) => service.download(id, version, signal));
    if (!result) return;
    if (!result.ok) {
      setNotice({ error: true, text: documentError(result.problem, "Download could not be completed.") });
      return;
    }
    const url = URL.createObjectURL(result.data.blob);
    const anchor = window.document.createElement("a");
    anchor.href = url;
    anchor.download = result.data.filename.replace(/[\\/\p{Cc}]/gu, "_") || "document.pdf";
    window.document.body.append(anchor);
    try { anchor.click(); }
    finally {
      anchor.remove();
      setTimeout(() => URL.revokeObjectURL(url), 0);
    }
  }

  async function requestJob(job: "retry" | "reindex") {
    clearAccepted();
    setNotice(null);
    const key = keys.current[job] ?? crypto.randomUUID();
    keys.current[job] = key;
    const result = await run((signal) => service[job](id, key, signal));
    if (!result) return;
    if (!result.ok) {
      setNotice({ error: true, text: documentError(result.problem, "Request could not be confirmed. Try again.") });
      return;
    }
    delete keys.current[job];
    refresh(job === "retry" ? "Retry accepted." : "Reindex accepted.");
  }

  async function remove() {
    setNotice(null);
    const result = await run((signal) => service.delete(id, signal));
    if (result?.ok) void navigate("/knowledge", { replace: true });
    else if (result) setNotice({ error: true, text: documentError(result.problem, "Deletion could not be confirmed.") });
  }

  return <>
    <header className="knowledge-heading detail-heading">
      <div><h1>{document.name}</h1>
        <p>{document.visibility === "COMPANY" ? "Company document" : "Private document"}</p>
      </div>
      <div className="knowledge-actions">
        <button className="knowledge-button knowledge-primary" type="button" disabled={pending || (!active && !latest)}
          onClick={() => void download()}>Download PDF</button>
        {canManage && <>
          {latest?.status === "FAILED" && !activeIngestion && <button type="button" className="knowledge-button"
            disabled={pending} onClick={() => void requestJob("retry")}>{jobLabels.retry}</button>}
          {active && !activeIngestion && <button type="button" className="knowledge-button"
            disabled={pending} onClick={() => void requestJob("reindex")}>{jobLabels.reindex}</button>}
          <button type="button" className="knowledge-button knowledge-danger" disabled={pending}
            onClick={() => { setNotice(null); setConfirmDelete(true); }}>Delete</button>
        </>}
      </div>
    </header>
    {document.description && <p className="knowledge-description">{document.description}</p>}
    {pending && !confirmDelete && <p role="status">Working…</p>}
    {notice && !confirmDelete && <p className={notice.error ? "knowledge-error" : undefined}
      role={notice.error ? "alert" : "status"}>{notice.text}</p>}
    <dl className="knowledge-summary">
      <div><dt>Document status</dt><dd><span className="knowledge-status" data-status={document.status}>
        {statusLabel[document.status]}</span></dd></div>
      <div><dt>Active version</dt><dd>{active ? `Version ${active.version_number} · Ready` : "No active version"}</dd>
        {active && <dd className="knowledge-muted">{active.page_count ?? "—"} pages · {active.chunk_count} chunks</dd>}</div>
      <div><dt>Latest ingestion</dt><dd>{latest ? `Version ${latest.version_number} · ${statusLabel[latest.status]}` : "No versions"}</dd>
        {latest?.error_code && <dd className="knowledge-muted">{latest.error_code}</dd>}</div>
    </dl>
    <section className="knowledge-card knowledge-history" aria-labelledby="version-heading">
      <h2 id="version-heading">Version history</h2>
      <div aria-busy={history === null}>
        {!history && <p className="knowledge-state" role="status">Loading versions…</p>}
        {history && !history.ok && <div className="knowledge-state">
          <p className="knowledge-error" role="alert">{documentError(history.problem, "Versions could not be loaded.")}</p>
          <button className="knowledge-button" type="button" onClick={() => {
            if (history.problem.code === "INVALID_CURSOR") setCursors([undefined]);
            setHistoryRevision((value) => value + 1);
          }}>{history.problem.code === "INVALID_CURSOR" ? "Return to first page" : "Retry versions"}</button>
        </div>}
        {history?.ok && (history.data.items.length === 0 ? <p className="knowledge-state">No versions yet.</p> :
          <div className="knowledge-table" role="region" aria-label="Version history table" tabIndex={0}>
            <table><thead><tr><th scope="col">Version</th><th scope="col">Status</th><th scope="col">Created</th>
              <th scope="col">PDF</th></tr></thead>
              <tbody>{history.data.items.map((version) => <tr key={version.id}>
                <th scope="row">Version {version.version_number}{version.is_active && <small> Active</small>}</th>
                <td>{statusLabel[version.status]}</td><td>{formatDate(version.created_at)}</td>
                <td><button type="button" className="knowledge-button" disabled={pending}
                  aria-label={`Download version ${version.version_number}`} onClick={() => void download(version.id)}>Download</button></td>
              </tr>)}</tbody></table>
          </div>)}
      </div>
      <DocumentPager label="Version pagination" page={cursors.length} previous={!!history && cursors.length > 1}
        next={!!next} loadPrevious={() => setCursors((values) => values.slice(0, -1))}
        loadNext={() => { if (next) setCursors((values) => [...values, next]); }} />
    </section>
    {confirmDelete && <DocumentDialog title="Delete document" pending={pending} close={() => {
      setConfirmDelete(false); setNotice(null);
    }}>
      <p>{document.name} will be removed from the library and search.</p>
      {notice?.error && <p role="alert" className="knowledge-error">{notice.text}</p>}
      <button className="knowledge-button knowledge-danger" type="button" disabled={pending} onClick={() => void remove()}>
        {pending ? "Deleting…" : "Confirm delete"}
      </button>
    </DocumentDialog>}
  </>;
}
