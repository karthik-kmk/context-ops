import type { AuthResponse, UserResponse } from "../../src/features/auth/authService";
import { canManageDocument, canReadDocument, ingesting } from "../../src/features/knowledge/documentService";
import type {
  DocumentRecord, DocumentService, DocumentVersion, MutationReceipt, Page, UploadReceipt, Visibility,
} from "../../src/features/knowledge/documentService";
import { apiFailure } from "../../src/shared/apiResult";
import type { ApiResult } from "../../src/shared/apiResult";

const timestamp = "2026-01-02T10:00:00Z";
const success = <T>(data: T): ApiResult<T> => ({ ok: true, data });
const missing = () => apiFailure(404, "DOCUMENT_NOT_FOUND", "Document unavailable");
const denied = () => apiFailure(403, "ADMIN_REQUIRED", "Administrator required");
const unavailable = () => apiFailure(503, "SERVICE_UNAVAILABLE", "Fixture request unavailable");
const conflict = () => apiFailure(409, "IDEMPOTENCY_CONFLICT", "Fixture key conflict");

function version(id: string, number: number, status: DocumentVersion["status"], active = false): DocumentVersion {
  return {
    id: `${id}-v${number}`, version_number: number, status, is_active: active, created_at: timestamp,
    page_count: status === "READY" ? 4 : null, chunk_count: status === "READY" ? 12 : 0,
    embedding_model: status === "READY" ? "fixture-embedding" : null,
    indexed_at: status === "READY" ? timestamp : null, error_code: status === "FAILED" ? "PARSING_FAILED" : null,
  };
}

function page<T>(items: T[], limit: number, cursor?: string): ApiResult<Page<T>> {
  const position = cursor === undefined ? 0 : Number(cursor.match(/^fixture-page-(\d+)$/)?.[1]);
  if (!Number.isSafeInteger(position)) return apiFailure(400, "INVALID_CURSOR", "Invalid cursor");
  const next = position + limit;
  return success({
    items: items.slice(position, next),
    has_more: next < items.length, next_cursor: next < items.length ? `fixture-page-${next}` : null,
  });
}

function fixturePdf() {
  const contents = "BT /F1 12 Tf 32 90 Td (ContextOps sample document) Tj ET";
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 150] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    `<< /Length ${contents.length} >>\nstream\n${contents}\nendstream`,
  ];
  let pdf = "%PDF-1.4\n";
  const offsets = objects.map((body, index) => {
    const offset = String(pdf.length).padStart(10, "0");
    pdf += `${index + 1} 0 obj\n${body}\nendobj\n`;
    return `${offset} 00000 n \n`;
  });
  const xref = pdf.length;
  return new Blob([pdf, `xref\n0 6\n0000000000 65535 f \n${offsets.join("")}trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`],
    { type: "application/pdf" });
}

export function createDocumentFixture(actor: (signal: AbortSignal) => Promise<ApiResult<AuthResponse>>, scenario?: string): DocumentService {
  const records = new Map<string, DocumentRecord>();
  const history = new Map<string, DocumentVersion[]>();
  const uploads = new Map<string, UploadReceipt>();
  const jobs = new Map<string, MutationReceipt>();
  const files = new Map<string, Blob>();
  let failList = scenario === "error";
  let sequence = 0;

  function put(id: string, name: string, owner: string, visibility: Visibility, versions: DocumentVersion[], description: string | null = null) {
    history.set(id, versions);
    const current = versions.find((item) => item.is_active);
    const latest = versions[0];
    const record: DocumentRecord = {
      id, name, owner_user_id: owner, description, visibility,
      created_at: records.get(id)?.created_at ?? timestamp,
      updated_at: records.has(id) ? new Date().toISOString() : timestamp,
      status: current ? "READY" : latest.status === "FAILED" ? "FAILED" : latest.status === "PROCESSING" ? "PROCESSING" : "PENDING",
      active_version: current ? {
        id: current.id, version_number: current.version_number, page_count: current.page_count,
        chunk_count: current.chunk_count, indexed_at: current.indexed_at, file_size_bytes: 815,
      } : null,
      latest_version: { id: latest.id, version_number: latest.version_number, status: latest.status, error_code: latest.error_code },
    };
    records.set(id, record);
    return record;
  }

  put("fixture-handbook", "Operations handbook", "admin", "COMPANY",
    [version("fixture-handbook", 2, "PROCESSING"), version("fixture-handbook", 1, "READY", true)],
    "Policies and procedures for day-to-day operations.");
  put("fixture-vendor", "Supplier onboarding", "admin", "COMPANY", [version("fixture-vendor", 1, "FAILED")]);
  put("fixture-travel", "Travel policy", "admin", "COMPANY", [version("fixture-travel", 1, "PENDING")]);
  put("fixture-retention", "Records retention", "admin", "COMPANY", [
    version("fixture-retention", 7, "READY", true),
    ...[6, 5, 4, 3, 2, 1].map((number) => version("fixture-retention", number, "SUPERSEDED")),
  ]);
  for (const [index, name] of ["Incident response", "Office access", "Expense policy", "Support handover",
    "Accessibility checklist", "Procurement policy", "Vendor contacts", "Business continuity"].entries()) {
    const id = `fixture-policy-${index}`;
    put(id, name, "admin", "COMPANY", [version(id, 1, "READY", true)]);
  }
  put("fixture-admin-private", "Avery's private notes", "admin", "PRIVATE", [version("fixture-admin-private", 1, "READY", true)]);
  put("fixture-employee-private", "Morgan's private notes", "employee", "PRIVATE", [version("fixture-employee-private", 1, "READY", true)]);

  async function withUser<T>(signal: AbortSignal, run: (user: UserResponse) => ApiResult<T>): Promise<ApiResult<T>> {
    const identity = await actor(signal);
    if (signal.aborted) return unavailable();
    if (!identity.ok) return identity;
    return run(identity.data.user);
  }

  function find(id: string, user: UserResponse) {
    const record = records.get(id);
    return record && canReadDocument(user, record) ? record : undefined;
  }

  function job(kind: "retry" | "reindex", id: string, key: string, signal: AbortSignal) {
    return withUser(signal, (user) => {
      const record = find(id, user);
      if (!record) return missing();
      if (!canManageDocument(user, record)) return denied();
      const replayKey = `${user.id}:${kind}:${key}`;
      const replay = jobs.get(replayKey);
      if (replay) return replay.document_id === id ? success(replay) : conflict();
      const versions = history.get(id) ?? [];
      const latest = versions[0];
      if (ingesting(latest?.status)) return apiFailure(409, "INGESTION_ALREADY_ACTIVE", "Ingestion already active");
      if (kind === "retry" && latest?.status !== "FAILED") return apiFailure(409, "DOCUMENT_RETRY_NOT_ALLOWED", "Retry unavailable");
      if (kind === "reindex" && !record.active_version) return apiFailure(409, "DOCUMENT_REINDEX_NOT_ALLOWED", "Reindex unavailable");
      const next = version(id, kind === "retry" ? latest.version_number : latest.version_number + 1, "PENDING");
      put(id, record.name, record.owner_user_id, record.visibility,
        [next, ...versions.slice(kind === "retry" ? 1 : 0)], record.description);
      const receipt: MutationReceipt = { document_id: id, version_id: next.id, version_number: next.version_number, status: "PENDING" };
      jobs.set(replayKey, receipt);
      return success(receipt);
    });
  }

  return {
    list: (query, signal) => withUser(signal, (user) => {
      if (failList) { failList = false; return unavailable(); }
      return page([...records.values()].filter((record) => canReadDocument(user, record) &&
        record.visibility === query.visibility && record.name.toLowerCase().includes(query.q.toLowerCase()) &&
        (!query.status || query.status === record.status)).sort((a, b) =>
        b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id)), query.limit, query.cursor);
    }),
    get: (id, signal) => withUser(signal, (user) => {
      const record = find(id, user);
      return record ? success(record) : missing();
    }),
    versions: (id, query, signal) => withUser(signal, (user) => find(id, user)
      ? page(history.get(id) ?? [], query.limit, query.cursor) : missing()),
    upload: (input, key, signal) => withUser(signal, (user) => {
      if (user.role !== "ADMIN" && input.visibility === "COMPANY") return denied();
      const scopedKey = `${user.id}:${key}`;
      const replay = uploads.get(scopedKey);
      if (replay) return success(replay);
      const id = `fixture-upload-${++sequence}`;
      const initial = version(id, 1, "PENDING");
      const record = put(id, input.name || input.file.name.replace(/\.pdf$/i, ""), user.id, input.visibility,
        [initial], input.description ?? null);
      records.set(id, { ...record, created_at: new Date().toISOString() });
      files.set(id, input.file);
      const receipt: UploadReceipt = {
        id, name: record.name, visibility: record.visibility, status: "PENDING", active_version_id: null,
        latest_version_id: initial.id, created_at: record.created_at,
      };
      uploads.set(scopedKey, receipt);
      return success(receipt);
    }),
    download: (id, target, signal) => withUser(signal, (user) => {
      const record = find(id, user);
      if (!record) return missing();
      if (target && !history.get(id)?.some((item) => item.id === target)) {
        return apiFailure(404, "DOCUMENT_FILE_UNAVAILABLE", "File unavailable");
      }
      return success({ blob: files.get(id) ?? fixturePdf(), filename: `${record.name}.pdf` });
    }),
    delete: (id, signal) => withUser(signal, (user) => {
      const record = find(id, user);
      if (!record) return missing();
      if (!canManageDocument(user, record)) return denied();
      records.delete(id);
      files.delete(id);
      history.delete(id);
      return success(undefined);
    }),
    retry: (id, key, signal) => job("retry", id, key, signal),
    reindex: (id, key, signal) => job("reindex", id, key, signal),
  };
}
