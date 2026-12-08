import { useCallback, useState } from "react";
import type { SubmitEvent } from "react";
import { Link } from "react-router";

import type { UserResponse } from "../auth/authService";
import { UploadDialog } from "./DocumentDialog";
import { canReadDocument, documentError, ingesting, statusLabel } from "./documentService";
import type { DocumentRecord, DocumentService, DocumentStatus, Page, UploadReceipt, Visibility } from "./documentService";
import { useDocumentRead } from "./useDocumentRead";
import type { SessionProblem } from "./useDocumentRead";
import "./knowledge.css";

export type KnowledgeProps = { service: DocumentService; user: UserResponse; onSessionProblem: SessionProblem };
type StatusFilter = Exclude<DocumentStatus, "DELETED">;
const filters: StatusFilter[] = ["READY", "PENDING", "PROCESSING", "FAILED"];
const pageSize = 10;

export function useKnowledgeView() {
  const [visibility, setVisibility] = useState<Visibility>("COMPANY");
  const [query, setQuery] = useState<{ q: string; status?: StatusFilter }>({ q: "" });
  const [cursors, setCursors] = useState<(string | undefined)[]>([undefined]);
  return { visibility, setVisibility, query, setQuery, cursors, setCursors };
}

export type KnowledgeView = ReturnType<typeof useKnowledgeView>;

export function DocumentPager({ label, page, previous, next, loadPrevious, loadNext }: {
  label: string; page: number; previous: boolean; next: boolean;
  loadPrevious: () => void; loadNext: () => void;
}) {
  return <nav className="knowledge-pager" aria-label={label}>
    <button type="button" className="knowledge-button" disabled={!previous} onClick={loadPrevious}>Previous</button>
    <span aria-live="polite">Page {page}</span>
    <button type="button" className="knowledge-button" disabled={!next} onClick={loadNext}>Next</button>
  </nav>;
}

export function Knowledge({ service, user, onSessionProblem, view }: KnowledgeProps & { view: KnowledgeView }) {
  const { visibility, setVisibility, query, setQuery, cursors, setCursors } = view;
  const [revision, setRevision] = useState(0);
  const [uploading, setUploading] = useState(false);
  const [uploaded, setUploaded] = useState<UploadReceipt | null>(null);
  const cursor = cursors.at(-1);
  const request = useCallback((signal: AbortSignal) =>
    service.list({ ...query, cursor, visibility, limit: pageSize }, signal),
  [service, query, cursor, visibility]);
  const pollList = useCallback((page: Page<DocumentRecord>) => page.items.some((item) =>
    item.visibility === visibility && canReadDocument(user, item) && ingesting(item.latest_version?.status)),
  [user, visibility]);
  const result = useDocumentRead(request, revision, onSessionProblem, pollList);
  const items = result?.ok
    ? result.data.items.filter((item) => item.visibility === visibility && canReadDocument(user, item)) : [];
  const next = result?.ok && result.data.has_more ? result.data.next_cursor : null;

  function selectScope(scope: Visibility) {
    if (scope === visibility) return;
    setVisibility(scope);
    setCursors([undefined]);
    setUploaded(null);
  }

  function applyFilters(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setQuery({ q: String(form.get("q") ?? "").trim(), status: filters.find((value) => value === form.get("status")) });
    setCursors([undefined]);
    setUploaded(null);
  }

  return <section className="knowledge" aria-labelledby="knowledge-heading">
    <header className="knowledge-heading">
      <h1 id="knowledge-heading">Knowledge Library</h1>
      <button className="knowledge-button knowledge-primary" type="button" onClick={() => setUploading(true)}>Upload PDF</button>
    </header>
    <div className="knowledge-card">
      <div className="knowledge-scopes" role="group" aria-label="Document visibility">
        <button type="button" aria-pressed={visibility === "COMPANY"} onClick={() => selectScope("COMPANY")}>Company</button>
        <button type="button" aria-pressed={visibility === "PRIVATE"} onClick={() => selectScope("PRIVATE")}>Private</button>
      </div>
      <form className="knowledge-filters" aria-label="Document filters" onSubmit={applyFilters}>
        <label>Search by name<input name="q" type="search" defaultValue={query.q} maxLength={255} placeholder="Search documents" /></label>
        <label>Status<select name="status" defaultValue={query.status ?? ""}><option value="">All statuses</option>
          {filters.map((value) => <option key={value} value={value}>{statusLabel[value]}</option>)}
        </select></label>
        <button type="submit" className="knowledge-button">Apply filters</button>
      </form>
      {uploaded && <p className="knowledge-state" role="status">
        Upload accepted. The document is pending ingestion.{" "}
        <Link className="knowledge-back" to={`/knowledge/${encodeURIComponent(uploaded.id)}`}>View uploaded document</Link>
      </p>}
      <div aria-busy={!result}>
        {!result && <p className="knowledge-state" role="status">Loading documents…</p>}
        {result && !result.ok && <div className="knowledge-state">
          <p className="knowledge-error" role="alert">{documentError(result.problem, "Documents could not be loaded.")}</p>
          <button className="knowledge-button" type="button" onClick={() => {
            if (result.problem.code === "INVALID_CURSOR") setCursors([undefined]);
            setRevision((value) => value + 1);
          }}>{result.problem.code === "INVALID_CURSOR" ? "Return to first page" : "Retry documents"}</button>
        </div>}
        {result?.ok && items.length === 0 && <p className="knowledge-state" role="status">No documents match this view.</p>}
        {items.length > 0 && <div className="knowledge-table" tabIndex={0} role="region" aria-label="Documents">
          <table>
            <thead><tr><th scope="col">Document</th><th scope="col">Status</th><th scope="col">Updated</th></tr></thead>
            <tbody>{items.map((item) => <tr key={item.id}>
              <th scope="row"><Link to={`/knowledge/${encodeURIComponent(item.id)}`}>{item.name}</Link></th>
              <td><span className="knowledge-status" data-status={item.status}>{statusLabel[item.status]}</span></td>
              <td>{formatDate(item.updated_at)}</td>
            </tr>)}</tbody>
          </table>
        </div>}
      </div>
      <DocumentPager label="Document pagination" page={cursors.length}
        previous={!!result && cursors.length > 1} next={!!next}
        loadPrevious={() => setCursors((items) => items.slice(0, -1))}
        loadNext={() => { if (next) setCursors((items) => [...items, next]); }} />
    </div>
    {uploading && <UploadDialog service={service} admin={user.role === "ADMIN"} onSessionProblem={onSessionProblem}
      close={() => setUploading(false)} onUploaded={(receipt) => {
        setUploading(false);
        setCursors([undefined]);
        setRevision((value) => value + 1);
        setUploaded(receipt);
      }} />}
  </section>;
}

export function formatDate(value: string | null) {
  return value ? new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(new Date(value)) : "—";
}
