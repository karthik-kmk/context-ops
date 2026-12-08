import { apiFailure } from "../../shared/apiResult";
import type { ApiResult, ProblemDetails } from "../../shared/apiResult";
import type { UserResponse } from "../auth/authService";

export type Visibility = "COMPANY" | "PRIVATE";
export type DocumentStatus = "PENDING" | "PROCESSING" | "READY" | "FAILED" | "DELETED";
export type VersionStatus = Exclude<DocumentStatus, "DELETED"> | "SUPERSEDED" | "CANCELLED";
type LatestVersion = { id: string; version_number: number; status: VersionStatus; error_code: string | null };
type ActiveVersion = {
  id: string; version_number: number; page_count: number | null; chunk_count: number;
  file_size_bytes: number; indexed_at: string | null;
};
export type DocumentRecord = {
  id: string; name: string; description: string | null; visibility: Visibility;
  owner_user_id: string; status: DocumentStatus; active_version: ActiveVersion | null;
  latest_version: LatestVersion | null; created_at: string; updated_at: string;
};
export type DocumentVersion = LatestVersion & {
  is_active: boolean; page_count: number | null; chunk_count: number;
  embedding_model: string | null; created_at: string; indexed_at: string | null;
};
export type Page<T> = { items: T[]; next_cursor: string | null; has_more: boolean };
export type DocumentQuery = {
  visibility: Visibility; q: string; status?: Exclude<DocumentStatus, "DELETED">;
  cursor?: string; limit: number;
};
export type UploadInput = { file: File; visibility: Visibility; name?: string; description?: string };
export type UploadReceipt = {
  id: string; name: string; visibility: Visibility; status: "PENDING";
  active_version_id: null; latest_version_id: string; created_at: string;
};
export type MutationReceipt = {
  document_id: string; version_id: string; version_number: number; status: "PENDING";
};
export type DocumentDownload = { blob: Blob; filename: string };
export type DocumentService = {
  list: (query: DocumentQuery, signal: AbortSignal) => Promise<ApiResult<Page<DocumentRecord>>>;
  get: (id: string, signal: AbortSignal) => Promise<ApiResult<DocumentRecord>>;
  versions: (id: string, query: { limit: number; cursor?: string }, signal: AbortSignal) => Promise<ApiResult<Page<DocumentVersion>>>;
  upload: (input: UploadInput, key: string, signal: AbortSignal) => Promise<ApiResult<UploadReceipt>>;
  download: (id: string, version: string | undefined, signal: AbortSignal) => Promise<ApiResult<DocumentDownload>>;
  delete: (id: string, signal: AbortSignal) => Promise<ApiResult<void>>;
  retry: (id: string, key: string, signal: AbortSignal) => Promise<ApiResult<MutationReceipt>>;
  reindex: (id: string, key: string, signal: AbortSignal) => Promise<ApiResult<MutationReceipt>>;
};

async function unavailable() {
  return apiFailure(503, "DOCUMENTS_UNAVAILABLE", "Knowledge Library is temporarily unavailable.");
}

export const unavailableDocumentService: DocumentService = {
  list: unavailable, get: unavailable, versions: unavailable, upload: unavailable,
  download: unavailable, delete: unavailable, retry: unavailable, reindex: unavailable,
};

export function canReadDocument(user: UserResponse, document: DocumentRecord) {
  return user.status === "ACTIVE" && !user.must_change_password && document.status !== "DELETED" &&
    (document.visibility === "COMPANY" || document.owner_user_id === user.id);
}

export function canManageDocument(user: UserResponse, document: DocumentRecord) {
  return canReadDocument(user, document) && (document.visibility === "PRIVATE" || user.role === "ADMIN");
}

export function ingesting(status: VersionStatus | undefined) {
  return status === "PENDING" || status === "PROCESSING";
}

export const statusLabel: Record<VersionStatus | DocumentStatus, string> = {
  PENDING: "Pending", PROCESSING: "Processing", READY: "Ready", FAILED: "Failed",
  SUPERSEDED: "Superseded", CANCELLED: "Cancelled", DELETED: "Deleted",
};

export function documentError(problem: ProblemDetails, fallback: string) {
  switch (problem.code) {
    case "DOCUMENTS_UNAVAILABLE": return "Knowledge Library is temporarily unavailable.";
    case "DOCUMENT_NOT_FOUND": return "This document is unavailable.";
    case "DOCUMENT_FILE_UNAVAILABLE": return "The original PDF is unavailable.";
    case "INGESTION_ALREADY_ACTIVE": return "Ingestion is already in progress.";
    case "DOCUMENT_RETRY_NOT_ALLOWED": return "This version is no longer eligible for retry.";
    case "DOCUMENT_REINDEX_NOT_ALLOWED": return "This document is no longer eligible for reindexing.";
    case "IDEMPOTENCY_CONFLICT": return "This request conflicts with a previous submission.";
    case "DOCUMENT_TOO_LARGE": return "Choose a PDF no larger than 25 MB.";
    case "INVALID_PDF_SIGNATURE": return "The file is not a valid PDF.";
    case "UNSUPPORTED_FILE_TYPE": return "Choose a PDF file.";
    case "INVALID_CURSOR": return "This page is no longer available. Return to the first page.";
    case "INVALID_CSRF": return "Security validation expired. Try the action again.";
    case "ORIGIN_DENIED": return "This address is not allowed to submit document changes.";
    case "ADMIN_REQUIRED": return "Only an administrator can manage company documents.";
    case "RATE_LIMITED": return "Too many requests. Wait a minute and try again.";
    default: return fallback;
  }
}
