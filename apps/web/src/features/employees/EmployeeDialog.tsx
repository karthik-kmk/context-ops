import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { ReactNode, SubmitEvent } from "react";

import { requestResult } from "../../shared/apiResult";
import type { ApiResult, ProblemDetails } from "../../shared/apiResult";
import type { Role, UserResponse } from "../auth/authService";
import { fieldValue, focusField } from "../auth/submission";
import { employeeError } from "./employeeService";
import type { EmployeeService, EmployeeTemporaryPassword } from "./employeeService";

export type EmployeeSelection = { type: "create" } | { type: "manage"; id: string };
type Operation = "role" | "reset" | "deactivate" | "reactivate";

const confirmation: Record<Operation, { title: string; submit: string; detail?: string }> = {
  role: { title: "Change role", submit: "Apply role" },
  reset: {
    title: "Reset password", submit: "Reset password",
    detail: "This revokes the employee's sessions and issues a new temporary password.",
  },
  deactivate: {
    title: "Deactivate employee", submit: "Deactivate",
    detail: "This revokes sessions, requests cancellation of active work, and cancels undispatched actions.",
  },
  reactivate: {
    title: "Reactivate employee", submit: "Reactivate",
    detail: "This restores account access. Previous sessions and cancelled work remain closed.",
  },
};

export function displayDate(value: string | null): string {
  if (value === null) return "Never";
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(new Date(value));
}

function Modal({ title, busy, onClose, children }: {
  title: string; busy: boolean; onClose: () => void; children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const titleId = useId();

  useLayoutEffect(() => {
    const element = dialog.current;
    const opener = document.activeElement;
    if (!element) return;
    element.showModal();
    return () => {
      element.close();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, []);

  useLayoutEffect(() => {
    heading.current?.focus();
  }, [title]);

  return (
    <dialog
      className="employee-dialog"
      ref={dialog}
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onClose();
      }}
    >
      <header className="employee-dialog-header">
        <h2 id={titleId} ref={heading} tabIndex={-1}>{title}</h2>
        <button type="button" className="directory-button" disabled={busy} onClick={onClose}>Close</button>
      </header>
      {children}
    </dialog>
  );
}

function TemporaryPassword({ result }: { result: EmployeeTemporaryPassword }) {
  const [copy, setCopy] = useState<"copied" | "failed" | null>(null);

  async function copyPassword() {
    try {
      await navigator.clipboard.writeText(result.temporary_password);
      setCopy("copied");
    } catch {
      setCopy("failed");
    }
  }

  return (
    <div className="employee-dialog-body">
      <p>Share this password securely with {result.employee.full_name}. It is shown only here.</p>
      <code className="employee-password">{result.temporary_password}</code>
      <p className="employee-help">Expires {displayDate(result.expires_at)}.</p>
      <div><button type="button" className="directory-button" onClick={() => void copyPassword()}>Copy temporary password</button></div>
      {copy === "copied" && <p role="status">Temporary password copied.</p>}
      {copy === "failed" && <p role="alert">Copy failed. Select and copy the password manually.</p>}
    </div>
  );
}

type EmployeeDialogProps = {
  selection: EmployeeSelection;
  service: EmployeeService;
  actorId: string;
  onClose: () => void;
  onSaved: () => void;
  onSessionProblem: (problem: ProblemDetails) => boolean;
};

export function EmployeeDialog({ selection, service, actorId, onClose, onSaved, onSessionProblem }: EmployeeDialogProps) {
  const [detail, setDetail] = useState<ApiResult<UserResponse> | null>(null);
  const [detailAttempt, setDetailAttempt] = useState(0);
  const [operation, setOperation] = useState<Operation | null>(null);
  const [role, setRole] = useState<Role>("EMPLOYEE");
  const [temporary, setTemporary] = useState<EmployeeTemporaryPassword | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [fields, setFields] = useState<Partial<Record<"email" | "full_name", string>>>({});
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const mounted = useRef(false);
  const fieldId = useId();
  const id = selection.type === "manage" ? selection.id : null;

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    if (id === null) return;
    const controller = new AbortController();
    void requestResult(() => service.detail(id, controller.signal)).then((result) => {
      if (controller.signal.aborted) return;
      if (!result.ok && onSessionProblem(result.problem)) return;
      setDetail(result);
    });
    return () => controller.abort();
  }, [id, service, detailAttempt, onSessionProblem]);

  async function save<T>(request: () => Promise<ApiResult<T>>, complete: (value: T) => void) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      const result = await requestResult(request);
      if (!mounted.current) return;
      if (result.ok) {
        onSaved();
        complete(result.data);
      } else if (!onSessionProblem(result.problem)) setError(employeeError(result.problem, "The employee change could not be saved. Try again."));
    } finally {
      inFlight.current = false;
      if (mounted.current) setBusy(false);
    }
  }

  function create(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (inFlight.current) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const email = fieldValue(data, "email").trim().toLowerCase();
    const fullName = fieldValue(data, "full_name").trim();
    const selectedRole: Role = data.get("role") === "ADMIN" ? "ADMIN" : "EMPLOYEE";
    const invalid: typeof fields = {};
    const emailInput = form.elements.namedItem("email");
    if (!email || email.length > 254 || (emailInput instanceof HTMLInputElement && emailInput.validity.typeMismatch)) {
      invalid.email = "Enter a valid work email address.";
    }
    if (!fullName || [...fullName].length > 150) invalid.full_name = "Enter a name of 1–150 characters.";
    setFields(invalid);
    if (invalid.full_name || invalid.email) {
      focusField(form, invalid.full_name ? "full_name" : "email");
      return;
    }
    void save(() => service.create({ email, full_name: fullName, role: selectedRole }), setTemporary);
  }

  function confirm(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (id === null) return;
    switch (operation) {
      case "role": void save(() => service.changeRole(id, { role }), onClose); break;
      case "reset": void save(() => service.resetPassword(id), setTemporary); break;
      case "deactivate": void save(() => service.deactivate(id), onClose); break;
      case "reactivate": void save(() => service.reactivate(id), onClose); break;
    }
  }

  function choose(next: Operation, user: UserResponse) {
    setError(null);
    setRole(user.role);
    setOperation(next);
  }

  const employee = detail?.ok ? detail.data : null;
  const config = operation ? confirmation[operation] : null;
  const title = temporary ? "Temporary password" : config?.title ??
    (selection.type === "create" ? "Add employee" : "Employee details");

  return (
    <Modal title={title} busy={busy} onClose={onClose}>
      {temporary ? <TemporaryPassword result={temporary} /> : selection.type === "create" ? (
        <form className="employee-dialog-body" aria-label="Add employee" noValidate onSubmit={create}>
          <fieldset className="employee-fields" disabled={busy}>
            <label htmlFor={`${fieldId}-name`}>Full name</label>
            <input id={`${fieldId}-name`} name="full_name" required autoComplete="off"
              aria-invalid={fields.full_name ? true : undefined}
              aria-describedby={fields.full_name ? `${fieldId}-name-error` : undefined} />
            {fields.full_name && <p className="directory-error" id={`${fieldId}-name-error`}>{fields.full_name}</p>}
            <label htmlFor={`${fieldId}-email`}>Work email</label>
            <input id={`${fieldId}-email`} name="email" type="email" required autoComplete="off"
              aria-invalid={fields.email ? true : undefined}
              aria-describedby={fields.email ? `${fieldId}-email-error` : undefined} />
            {fields.email && <p className="directory-error" id={`${fieldId}-email-error`}>{fields.email}</p>}
            <label htmlFor={`${fieldId}-role`}>Role</label>
            <select id={`${fieldId}-role`} name="role" defaultValue="EMPLOYEE">
              <option value="EMPLOYEE">Employee</option>
              <option value="ADMIN">Administrator</option>
            </select>
            <div><button type="submit" className="directory-button directory-primary">{busy ? "Creating…" : "Create employee"}</button></div>
          </fieldset>
        </form>
      ) : detail === null ? <p className="employee-dialog-body" role="status">Loading employee…</p>
        : !detail.ok ? (
          <div className="employee-dialog-body">
            <p className="directory-error" role="alert">{employeeError(detail.problem, "Employee details could not be loaded.")}</p>
            <div><button className="directory-button" type="button" onClick={() => {
              setDetail(null);
              setDetailAttempt((attempt) => attempt + 1);
            }}>Retry details</button></div>
          </div>
        ) : config && employee ? (
          <form className="employee-dialog-body" aria-label={config.title} onSubmit={confirm}>
            <p>{employee.full_name} <span className="employee-help">({employee.email})</span></p>
            {config.detail && <p>{config.detail}</p>}
            <fieldset className="employee-fields" disabled={busy}>
              {operation === "role" && (
                <>
                  <label htmlFor={`${fieldId}-change-role`}>New role</label>
                  <select id={`${fieldId}-change-role`} value={role} onChange={(event) => {
                    setRole(event.currentTarget.value === "ADMIN" ? "ADMIN" : "EMPLOYEE");
                  }}>
                    <option value="EMPLOYEE">Employee</option>
                    <option value="ADMIN">Administrator</option>
                  </select>
                </>
              )}
              <div className="employee-dialog-actions">
                <button type="button" className="directory-button" onClick={() => {
                  setError(null);
                  setOperation(null);
                }}>Back</button>
                <button type="submit" className="directory-button directory-primary"
                  disabled={operation === "role" && role === employee.role}>
                  {busy ? "Saving…" : config.submit}
                </button>
              </div>
            </fieldset>
          </form>
        ) : (
          <div className="employee-dialog-body">
            <dl className="employee-details">
              <dt>Name</dt><dd>{detail.data.full_name}</dd>
              <dt>Work email</dt><dd>{detail.data.email}</dd>
              <dt>Role</dt><dd>{detail.data.role === "ADMIN" ? "Administrator" : "Employee"}</dd>
              <dt>Status</dt><dd>{detail.data.status === "ACTIVE" ? "Active" : "Inactive"}</dd>
              <dt>Created</dt><dd>{displayDate(detail.data.created_at)}</dd>
              <dt>Last sign-in</dt><dd>{displayDate(detail.data.last_login_at)}</dd>
            </dl>
            {detail.data.id !== actorId ? (
              <div className="employee-dialog-actions">
                <button className="directory-button" type="button" onClick={() => choose("role", detail.data)}>Change role</button>
                <button className="directory-button" type="button" onClick={() => choose("reset", detail.data)}>Reset password</button>
                {detail.data.status === "ACTIVE" ? (
                  <button className="directory-button directory-danger" type="button" onClick={() => choose("deactivate", detail.data)}>
                    Deactivate employee
                  </button>
                ) : (
                  <button className="directory-button" type="button" onClick={() => choose("reactivate", detail.data)}>
                    Reactivate employee
                  </button>
                )}
              </div>
            ) : <p className="employee-help">Another administrator can manage your employee access.</p>}
          </div>
        )}
      {busy && <p className="employee-dialog-feedback" role="status">Saving changes…</p>}
      {error && <p className="employee-dialog-feedback directory-error" role="alert">{error}</p>}
    </Modal>
  );
}
