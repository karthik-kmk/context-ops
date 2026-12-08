import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { ReactNode, SubmitEvent } from "react";

import { requestResult } from "../../shared/apiResult";
import type { ApiResult } from "../../shared/apiResult";
import { documentError } from "./documentService";
import type { DocumentService, UploadInput, Visibility } from "./documentService";
import type { SessionProblem } from "./useDocumentRead";

export function DocumentDialog({ title, pending, close, children }: {
  title: string; pending: boolean; close: () => void; children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const titleId = useId();
  useLayoutEffect(() => {
    const element = dialog.current;
    const opener = document.activeElement;
    element?.showModal();
    heading.current?.focus();
    return () => {
      element?.close();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, []);
  return (
    <dialog ref={dialog} className="knowledge-dialog" aria-labelledby={titleId}
      onCancel={(event) => { event.preventDefault(); if (!pending) close(); }}>
      <header className="knowledge-heading">
        <h2 id={titleId} ref={heading} tabIndex={-1}>{title}</h2>
        <button type="button" className="knowledge-button" disabled={pending} onClick={close}>Close</button>
      </header>
      {children}
    </dialog>
  );
}

export function useDocumentAction(onSessionProblem: SessionProblem) {
  const running = useRef<AbortController | null>(null);
  const [pending, setPending] = useState(false);
  useEffect(() => () => running.current?.abort(), []);

  async function run<T>(action: (signal: AbortSignal) => Promise<ApiResult<T>>) {
    if (running.current) return;
    const controller = new AbortController();
    running.current = controller;
    setPending(true);
    try {
      const result = await requestResult(() => action(controller.signal));
      if (controller.signal.aborted || (!result.ok && onSessionProblem(result.problem))) return;
      return result;
    } finally {
      running.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  }
  return { pending, run };
}

function validateUpload(input: UploadInput) {
  if (!input.file.size) return "Choose a non-empty PDF.";
  if (input.file.type.toLowerCase() !== "application/pdf") return "Choose a PDF file.";
  if (input.file.size > 25_000_000) return "Choose a PDF no larger than 25 MB.";
  if ([...(input.name ?? "")].length > 255) return "Name must be 255 characters or fewer.";
  if ([...(input.description ?? "")].length > 2000) return "Description must be 2,000 characters or fewer.";
  return null;
}

export function UploadDialog({ service, admin, close, onUploaded, onSessionProblem }: {
  service: DocumentService; admin: boolean; close: () => void; onUploaded: (visibility: Visibility) => void;
  onSessionProblem: SessionProblem;
}) {
  const [error, setError] = useState<string | null>(null);
  const previous = useRef<{ input: UploadInput; key: string } | null>(null);
  const inputFile = useRef<HTMLInputElement>(null);
  const { run, pending } = useDocumentAction(onSessionProblem);

  async function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const file = inputFile.current?.files?.[0];
    if (!file) {
      setError("Choose a PDF to upload.");
      return;
    }
    const fields = new FormData(event.currentTarget);
    const input: UploadInput = {
      file, visibility: admin && fields.get("visibility") === "COMPANY" ? "COMPANY" : "PRIVATE",
      name: String(fields.get("name") ?? "").trim() || undefined,
      description: String(fields.get("description") ?? "").trim() || undefined,
    };
    const invalid = validateUpload(input);
    setError(invalid);
    if (invalid) return;
    const saved = previous.current;
    const key = saved?.input.file === input.file && saved.input.visibility === input.visibility &&
      saved.input.name === input.name && saved.input.description === input.description
      ? saved.key : crypto.randomUUID();
    previous.current = { input, key };
    const result = await run((signal) => service.upload(input, key, signal));
    if (result?.ok) onUploaded(result.data.visibility);
    else if (result) setError(documentError(result.problem, "Upload could not be confirmed. Retry with the same file and details."));
  }

  return (
    <DocumentDialog title="Upload PDF" pending={pending} close={close}>
      <form className="knowledge-form" onSubmit={(event) => void submit(event)}>
        <fieldset disabled={pending} className="knowledge-form">
          <label>PDF file<input ref={inputFile} name="file" type="file" accept="application/pdf,.pdf" aria-describedby="knowledge-file-help" /></label>
          <small id="knowledge-file-help">Text-based PDF up to 25 MB.</small>
          <label>Name <input name="name" maxLength={255} placeholder="Defaults to the file name" /></label>
          <label>Description <textarea name="description" rows={3} maxLength={2000} /></label>
          <label>Visibility <select name="visibility" defaultValue="PRIVATE">
            <option value="PRIVATE">Private</option>
            {admin && <option value="COMPANY">Company</option>}
          </select></label>
        </fieldset>
        {error && <p className="knowledge-error" role="alert">{error}</p>}
        <button type="submit" className="knowledge-button knowledge-primary" disabled={pending}>
          {pending ? "Uploading…" : "Upload document"}
        </button>
      </form>
    </DocumentDialog>
  );
}
