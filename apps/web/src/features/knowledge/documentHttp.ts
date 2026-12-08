import { isRecord, jsonResponse, noContent } from "../../shared/identityHttp";
import type { IdentityHttp } from "../../shared/identityHttp";
import { isTimestamp } from "../auth/authHttp";
import type {
  DocumentDownload, DocumentRecord, DocumentService, DocumentVersion, MutationReceipt, Page, UploadReceipt,
} from "./documentService";

const statuses = ["PENDING", "PROCESSING", "READY", "FAILED", "DELETED"];
const versionStatuses = ["PENDING", "PROCESSING", "READY", "FAILED", "SUPERSEDED", "CANCELLED"];
const id = (value: unknown) => typeof value === "string" && value.length > 0;
const integer = (value: unknown, minimum: number) =>
  typeof value === "number" && Number.isSafeInteger(value) && value >= minimum;
const nullableText = (value: unknown) => value === null || typeof value === "string";
const nullableDate = (value: unknown) => value === null || isTimestamp(value);
const visibility = (value: unknown) => value === "COMPANY" || value === "PRIVATE";

function isLatest(data: unknown): data is NonNullable<DocumentRecord["latest_version"]> {
  return isRecord(data) && id(data.id) && integer(data.version_number, 1)
    && typeof data.status === "string" && versionStatuses.includes(data.status) && nullableText(data.error_code);
}

function isActive(data: unknown): data is NonNullable<DocumentRecord["active_version"]> {
  return isRecord(data) && id(data.id) && integer(data.version_number, 1)
    && (data.page_count === null || integer(data.page_count, 1)) && integer(data.chunk_count, 0)
    && integer(data.file_size_bytes, 1) && nullableDate(data.indexed_at);
}

function isDocument(data: unknown): data is DocumentRecord {
  return isRecord(data) && id(data.id) && typeof data.name === "string" && nullableText(data.description)
    && visibility(data.visibility) && id(data.owner_user_id)
    && typeof data.status === "string" && statuses.includes(data.status)
    && (data.active_version === null || isActive(data.active_version))
    && (data.latest_version === null || isLatest(data.latest_version))
    && isTimestamp(data.created_at) && isTimestamp(data.updated_at);
}

function isVersion(data: unknown): data is DocumentVersion {
  return isRecord(data) && typeof data.is_active === "boolean"
    && (data.page_count === null || integer(data.page_count, 1)) && integer(data.chunk_count, 0)
    && nullableText(data.embedding_model) && isTimestamp(data.created_at) && nullableDate(data.indexed_at)
    && isLatest(data);
}

function pageResponse<T>(validate: (data: unknown) => data is T) {
  return jsonResponse((data): data is Page<T> =>
    isRecord(data) && Array.isArray(data.items) && data.items.every(validate)
      && (data.has_more === true ? id(data.next_cursor) : data.has_more === false && data.next_cursor === null));
}

const documentResponse = jsonResponse(isDocument);
const documentPage = pageResponse(isDocument);
const versionPage = pageResponse(isVersion);
const acceptedUpload = jsonResponse((data): data is UploadReceipt =>
  isRecord(data) && id(data.id) && typeof data.name === "string" && visibility(data.visibility)
    && data.status === "PENDING" && data.active_version_id === null && id(data.latest_version_id)
    && isTimestamp(data.created_at), 202);
const acceptedMutation = jsonResponse((data): data is MutationReceipt =>
  isRecord(data) && id(data.document_id) && id(data.version_id)
    && integer(data.version_number, 1) && data.status === "PENDING", 202);

function filenameFromDisposition(header: string | null) {
  const fallback = "document.pdf";
  if (!header || !/^attachment(?:\s*;|$)/i.test(header)) return fallback;
  const encoded = /;\s*filename\*\s*=\s*utf-8'[^']*'([^;\s]+)/i.exec(header)?.[1];
  let name = /;\s*filename\s*=\s*(?:"([^"]*)"|([^;]+))/i.exec(header)?.slice(1).find(Boolean) ?? "";
  if (encoded) {
    try { name = decodeURIComponent(encoded); }
    catch { /* Use the plain filename if the extended value is invalid. */ }
  }
  const safe = name.split(/[\\/]/u).at(-1)?.replace(/[<>:"|?*\p{Cc}\p{Cf}]/gu, "_").trim();
  if (!safe || !/\.pdf$/i.test(safe) || /^(?:\.|con\.|prn\.|aux\.|nul\.|com[0-9]\.|lpt[0-9]\.)/i.test(safe)) {
    return fallback;
  }
  return safe.length <= 180 ? safe : `${safe.slice(0, 176)}.pdf`;
}

async function pdfResponse(response: Response): Promise<DocumentDownload> {
  const contentType = response.headers.get("content-type")?.split(";")[0].trim().toLowerCase();
  if (response.status !== 200 || contentType !== "application/pdf") throw new Error("Expected PDF");
  const blob = await response.blob();
  if (blob.size === 0) throw new Error("Empty PDF");
  return { blob, filename: filenameFromDisposition(response.headers.get("content-disposition")) };
}

function documentPath(documentId: string) {
  return `/documents/${encodeURIComponent(documentId)}`;
}

export function createDocumentHttpService(http: IdentityHttp): DocumentService {
  return {
    list(query, signal) {
      const parameters = new URLSearchParams({ visibility: query.visibility, limit: String(query.limit) });
      if (query.q) parameters.set("q", query.q);
      if (query.status) parameters.set("status", query.status);
      if (query.cursor !== undefined) parameters.set("cursor", query.cursor);
      return http.get(`/documents?${parameters}`, documentPage, signal);
    },
    get: (documentId, signal) => http.get(documentPath(documentId), documentResponse, signal),
    versions(documentId, query, signal) {
      const parameters = new URLSearchParams({ limit: String(query.limit) });
      if (query.cursor !== undefined) parameters.set("cursor", query.cursor);
      return http.get(`${documentPath(documentId)}/versions?${parameters}`, versionPage, signal);
    },
    upload(input, key, signal) {
      const form = new FormData();
      form.append("file", input.file);
      form.append("visibility", input.visibility);
      if (input.name !== undefined) form.append("name", input.name);
      if (input.description !== undefined) form.append("description", input.description);
      return http.mutate("POST", "/documents", acceptedUpload, form, { signal, idempotencyKey: key });
    },
    download(documentId, versionId, signal) {
      const query = versionId === undefined ? "" : `?${new URLSearchParams({ version_id: versionId })}`;
      return http.get(`${documentPath(documentId)}/download${query}`, pdfResponse, signal, "application/pdf");
    },
    delete: (documentId, signal) => http.mutate("DELETE", documentPath(documentId), noContent, undefined, { signal }),
    retry: (documentId, key, signal) => http.mutate(
      "POST", `${documentPath(documentId)}/retry`, acceptedMutation, undefined, { signal, idempotencyKey: key },
    ),
    reindex: (documentId, key, signal) => http.mutate(
      "POST", `${documentPath(documentId)}/reindex`, acceptedMutation, undefined, { signal, idempotencyKey: key },
    ),
  };
}
