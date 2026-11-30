import { useEffect, useMemo, useRef, useState } from "react";
import type { SubmitEvent } from "react";

import { requestResult } from "../../shared/apiResult";
import type { ApiResult, ProblemDetails } from "../../shared/apiResult";
import type { EmployeeStatus, Role } from "../auth/authService";
import { displayDate, EmployeeDialog } from "./EmployeeDialog";
import type { EmployeeSelection } from "./EmployeeDialog";
import { employeeError } from "./employeeService";
import type { EmployeePage, EmployeeQuery, EmployeeService } from "./employeeService";
import "./employees.css";

type Filters = { q: string; role: Role | ""; status: EmployeeStatus | "" };
type LoadedPage = { request: EmployeeQuery; revision: number; result: ApiResult<EmployeePage> };

export function Employees({ service, actorId, onSessionProblem }: {
  service: EmployeeService; actorId: string; onSessionProblem: (problem: ProblemDetails) => boolean;
}) {
  const [filters, setFilters] = useState<Filters>({ q: "", role: "", status: "" });
  const [cursors, setCursors] = useState<(string | undefined)[]>([undefined]);
  const [loaded, setLoaded] = useState<LoadedPage | null>(null);
  const [revision, setRevision] = useState(0);
  const [selection, setSelection] = useState<EmployeeSelection | null>(null);
  const addButton = useRef<HTMLButtonElement>(null);
  const cursor = cursors.at(-1);
  const request = useMemo<EmployeeQuery>(() => ({
    q: filters.q || undefined,
    role: filters.role || undefined,
    status: filters.status || undefined,
    limit: 20,
    cursor,
  }), [filters, cursor]);

  useEffect(() => {
    const controller = new AbortController();
    void requestResult(() => service.list(request, controller.signal)).then((result) => {
      if (controller.signal.aborted) return;
      if (!result.ok && onSessionProblem(result.problem)) return;
      setLoaded({ request, revision, result });
    });
    return () => controller.abort();
  }, [service, request, revision, onSessionProblem]);

  function applyFilters(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const q = String(data.get("q") ?? "").trim();
    const role = data.get("role");
    const status = data.get("status");
    setCursors([undefined]);
    setFilters({
      q,
      role: role === "ADMIN" || role === "EMPLOYEE" ? role : "",
      status: status === "ACTIVE" || status === "INACTIVE" ? status : "",
    });
  }

  function refresh() {
    setCursors([undefined]);
    setRevision((attempt) => attempt + 1);
  }

  function closeDialog() {
    setSelection(null);
    requestAnimationFrame(() => {
      if (document.activeElement === document.body) addButton.current?.focus();
    });
  }

  const result = loaded?.request === request && loaded.revision === revision ? loaded.result : null;
  const page = result?.ok ? result.data : null;
  const next = page?.has_more ? page.next_cursor : null;

  return (
    <section className="employee-directory" aria-labelledby="directory-heading">
      <header className="directory-header">
        <h1 id="directory-heading">Employees</h1>
        <button type="button" className="directory-button directory-primary" ref={addButton}
          onClick={() => setSelection({ type: "create" })}>Add employee</button>
      </header>
      <form className="directory-filters" aria-label="Employee filters" onSubmit={applyFilters}>
        <label>Search <input type="search" name="q" maxLength={254} placeholder="Name or email" /></label>
        <label>Role <select name="role">
          <option value="">All roles</option>
          <option value="ADMIN">Administrator</option>
          <option value="EMPLOYEE">Employee</option>
        </select></label>
        <label>Status <select name="status">
          <option value="">All statuses</option>
          <option value="ACTIVE">Active</option>
          <option value="INACTIVE">Inactive</option>
        </select></label>
        <button type="submit" className="directory-button">Apply filters</button>
      </form>
      <div className="directory-results" aria-busy={result === null}>
        {result?.ok ? result.data.items.length > 0 ? (
          <div className="directory-table-wrap" role="region" tabIndex={0} aria-label="Employee list">
            <table>
              <thead><tr>
                <th scope="col">Employee</th><th scope="col">Role</th><th scope="col">Status</th>
                <th scope="col">Created</th><th scope="col">Last sign-in</th><th scope="col">Actions</th>
              </tr></thead>
              <tbody>
                {result.data.items.map((user) => (
                  <tr key={user.id}>
                    <th scope="row">{user.full_name}<small>{user.email}</small></th>
                    <td>{user.role === "ADMIN" ? "Administrator" : "Employee"}</td>
                    <td><span className="directory-status" data-active={user.status === "ACTIVE"}>
                      {user.status === "ACTIVE" ? "Active" : "Inactive"}
                    </span></td>
                    <td>{displayDate(user.created_at)}</td>
                    <td>{displayDate(user.last_login_at)}</td>
                    <td><button className="directory-button" type="button" aria-label={`View ${user.full_name}`}
                      onClick={() => setSelection({ type: "manage", id: user.id })}>View</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <p role="status">No employees match these filters.</p>
          : result ? (
            <div className="directory-load-error">
              <p className="directory-error" role="alert">{employeeError(result.problem, "Employees could not be loaded.")}</p>
              <button type="button" className="directory-button" onClick={refresh}>
                {result.problem.code === "INVALID_CURSOR" ? "Return to first page" : "Retry directory"}
              </button>
            </div>
          ) : <p role="status">Loading employees…</p>}
      </div>
      <nav className="directory-pages" aria-label="Employee pagination">
        <button type="button" className="directory-button" disabled={cursors.length === 1 || result === null}
          onClick={() => setCursors((history) => history.slice(0, -1))}>Previous</button>
        <span aria-live="polite">Page {cursors.length}</span>
        <button type="button" className="directory-button" disabled={!next}
          onClick={() => { if (next) setCursors((history) => [...history, next]); }}>Next</button>
      </nav>
      {selection && (
        <EmployeeDialog selection={selection} service={service} actorId={actorId}
          onClose={closeDialog} onSaved={refresh} onSessionProblem={onSessionProblem} />
      )}
    </section>
  );
}
