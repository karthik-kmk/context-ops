import { describe, expect, it, vi } from "vitest";

import { createIdentityHttp } from "../../shared/identityHttp";
import { createDocumentHttpService } from "./documentHttp";
import type { DocumentRecord, DocumentVersion, MutationReceipt, UploadReceipt } from "./documentService";

const sampleDocument: DocumentRecord = {
  id: "document-id", name: "Review document", description: null, owner_user_id: "admin",
  visibility: "PRIVATE", status: "READY",
  active_version: { id: "old-version", version_number: 1, page_count: 1, chunk_count: 2, file_size_bytes: 20, indexed_at: null },
  latest_version: { id: "new-version", version_number: 2, status: "PROCESSING", error_code: null },
  created_at: "2026-01-02T10:00:00Z", updated_at: "2026-01-02T10:00:00Z",
};
const version: DocumentVersion = {
  ...sampleDocument.latest_version!, is_active: false, page_count: null, chunk_count: 0,
  embedding_model: null, created_at: sampleDocument.created_at, indexed_at: null,
};
const uploadReceipt: UploadReceipt = {
  id: sampleDocument.id, name: sampleDocument.name, visibility: "PRIVATE", status: "PENDING",
  active_version_id: null, latest_version_id: "old-version", created_at: sampleDocument.created_at,
};
const receipt: MutationReceipt = { document_id: sampleDocument.id, version_id: "new-version", version_number: 2, status: "PENDING" };

function json(data: unknown, status = 200, type = "application/json") {
  return new Response(JSON.stringify(data), { status, headers: { "Content-Type": type } });
}
function setup() {
  const fetcher = vi.fn<typeof fetch>();
  return { fetcher, service: createDocumentHttpService(createIdentityHttp(fetcher)), signal: new AbortController().signal };
}
const path = "/api/v1/documents";
const csrf = (token: string) => json({ csrf_token: token });

describe("document HTTP contracts", () => {
  it("uses unchanged opaque cursors and decodes list, detail and versions", async () => {
    const { fetcher, service, signal } = setup();
    const cursor = "+/?&opaque=";
    const list = { items: [sampleDocument], has_more: true, next_cursor: cursor };
    const history = { items: [version], has_more: false, next_cursor: null };
    fetcher.mockResolvedValueOnce(json(list)).mockResolvedValueOnce(json(sampleDocument)).mockResolvedValueOnce(json(history));
    expect(await service.list({ visibility: "PRIVATE", status: "READY", q: "A+B & C", limit: 10, cursor }, signal))
      .toEqual({ ok: true, data: list });
    expect(await service.get("safe/id", signal)).toEqual({ ok: true, data: sampleDocument });
    expect(await service.versions("safe/id", { limit: 5, cursor }, signal)).toEqual({ ok: true, data: history });
    const urls = fetcher.mock.calls.map(([input]) => new URL(String(input), "http://127.0.0.1:5173"));
    expect(urls.map((url) => url.pathname)).toEqual([path, `${path}/safe%2Fid`, `${path}/safe%2Fid/versions`]);
    expect(Object.fromEntries(urls[0].searchParams)).toEqual({ visibility: "PRIVATE", status: "READY", q: "A+B & C", limit: "10", cursor });
    expect(Object.fromEntries(urls[2].searchParams)).toEqual({ limit: "5", cursor });
    for (const [, options] of fetcher.mock.calls) {
      expect(options).toMatchObject({ method: "GET", signal, credentials: "same-origin", cache: "no-store", redirect: "error" });
      expect(new Headers(options?.headers).has("X-CSRF-Token")).toBe(false);
    }
  });

  it("submits multipart, retries and reindexes with fresh CSRF and preserves caller keys", async () => {
    const { fetcher, service, signal } = setup();
    const deleted = new Response(null, { status: 204 });
    const parseDelete = vi.spyOn(deleted, "json");
    fetcher.mockResolvedValueOnce(csrf("upload-token")).mockResolvedValueOnce(json(uploadReceipt, 202))
      .mockResolvedValueOnce(csrf("delete-token")).mockResolvedValueOnce(deleted)
      .mockResolvedValueOnce(csrf("retry-token")).mockResolvedValueOnce(json(receipt, 202))
      .mockResolvedValueOnce(csrf("reindex-token")).mockResolvedValueOnce(json(receipt, 202));
    const file = new File(["%PDF-1.7"], "report.pdf", { type: "application/pdf" });
    expect(await service.upload({ file, name: "Report", description: "Summary", visibility: "PRIVATE" }, "upload-key", signal))
      .toEqual({ ok: true, data: uploadReceipt });
    expect(await service.delete(sampleDocument.id, signal)).toEqual({ ok: true, data: undefined });
    expect(await service.retry(sampleDocument.id, "retry-key", signal)).toEqual({ ok: true, data: receipt });
    expect(await service.reindex(sampleDocument.id, "reindex-key", signal)).toEqual({ ok: true, data: receipt });
    expect(parseDelete).not.toHaveBeenCalled();
    const requests = fetcher.mock.calls;
    expect(requests.filter((_, index) => index % 2 === 0).map(([url]) => url)).toEqual(Array(4).fill("/api/v1/auth/csrf"));
    expect(requests.filter((_, index) => index % 2 === 1).map(([url, options]) => {
      const headers = new Headers(options?.headers);
      return [url, options?.method, headers.get("X-CSRF-Token"), headers.get("Idempotency-Key")];
    })).toEqual([
      [path, "POST", "upload-token", "upload-key"],
      [`${path}/document-id`, "DELETE", "delete-token", null],
      [`${path}/document-id/retry`, "POST", "retry-token", "retry-key"],
      [`${path}/document-id/reindex`, "POST", "reindex-token", "reindex-key"],
    ]);
    expect(requests[1][1]?.body).toBeInstanceOf(FormData);
    expect(Object.fromEntries(requests[1][1]?.body as FormData)).toEqual({
      file, name: "Report", description: "Summary", visibility: "PRIVATE",
    });
    for (const [, options] of requests) {
      expect(options).toMatchObject({ signal, credentials: "same-origin", cache: "no-store" });
      expect(new Headers(options?.headers).has("Content-Type")).toBe(false);
    }
  });

  it("handles PDF bytes and filenames while keeping errors out of the binary path", async () => {
    const { fetcher, service, signal } = setup();
    const pdf = (disposition: string) => new Response("%PDF-1.7", { headers: {
      "Content-Type": "application/pdf", "Content-Disposition": disposition,
    } });
    fetcher.mockResolvedValueOnce(pdf("attachment; filename=\"document.pdf\"; filename*=UTF-8''%E2%82%AC%20report.pdf"))
      .mockResolvedValueOnce(pdf("attachment; filename*=UTF-8''..%2Fstorage%2Fprivate%2Freport.pdf"))
      .mockResolvedValueOnce(json({ code: "DOCUMENT_FILE_UNAVAILABLE", detail: "/private/storage" }, 404, "application/problem+json"))
      .mockResolvedValueOnce(json({ unexpected: true }));
    const downloaded = await service.download("document-id", undefined, signal);
    expect(downloaded).toMatchObject({ ok: true, data: { filename: "€ report.pdf" } });
    if (downloaded.ok) expect(await downloaded.data.blob.text()).toBe("%PDF-1.7");
    expect(await service.download("document-id", "id/with?", signal)).toMatchObject({ ok: true, data: { filename: "report.pdf" } });
    expect(await service.download("document-id", undefined, signal)).toMatchObject({
      ok: false, problem: { status: 404, code: "DOCUMENT_FILE_UNAVAILABLE", detail: "Request failed" },
    });
    expect(await service.download("document-id", undefined, signal)).toMatchObject({ ok: false, problem: { code: "INVALID_RESPONSE" } });
    expect(fetcher.mock.calls[0][0]).toBe(`${path}/document-id/download`);
    expect(fetcher.mock.calls[1][0]).toBe(`${path}/document-id/download?version_id=id%2Fwith%3F`);
    expect(new Headers(fetcher.mock.calls[0][1]?.headers).get("Accept")).toBe("application/pdf, application/problem+json");
  });

  it("never auto-replays mutations and blocks a mutation if the session expires or aborts during CSRF", async () => {
    const { fetcher, service, signal } = setup();
    fetcher.mockResolvedValueOnce(csrf("first")).mockRejectedValueOnce(new TypeError("Connection dropped"))
      .mockResolvedValueOnce(csrf("second")).mockResolvedValueOnce(json(receipt, 202))
      .mockResolvedValueOnce(json({ code: "UNAUTHENTICATED", detail: "Raw server detail" }, 401, "application/problem+json"))
      .mockResolvedValueOnce(json({ code: "ADMIN_REQUIRED", detail: "Raw server detail" }, 403, "application/problem+json"));
    expect(await service.retry("document-id", "same-key", signal)).toMatchObject({ ok: false, problem: { status: 503 } });
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(await service.retry("document-id", "same-key", signal)).toMatchObject({ ok: true });
    expect(new Headers(fetcher.mock.calls[3][1]?.headers).get("Idempotency-Key")).toBe("same-key");
    expect(await service.delete("document-id", signal)).toMatchObject({ ok: false, problem: { status: 401 } });
    expect(await service.get("document-id", signal)).toMatchObject({ ok: false, problem: { status: 403, code: "ADMIN_REQUIRED", detail: "Request failed" } });
    expect(fetcher).toHaveBeenCalledTimes(6);
    const controller = new AbortController();
    fetcher.mockImplementationOnce(async () => { controller.abort(); return csrf("late"); });
    expect(await service.delete("document-id", controller.signal)).toMatchObject({ ok: false });
    expect(fetcher).toHaveBeenCalledTimes(7);
  });

  it("rejects malformed DTOs and unexpected success statuses", async () => {
    const { fetcher, service, signal } = setup();
    fetcher.mockResolvedValueOnce(json({ ...sampleDocument, latest_version: { ...version, status: "QUEUED" } }))
      .mockResolvedValueOnce(csrf("delete")).mockResolvedValueOnce(json({}));
    expect(await service.get("document-id", signal)).toMatchObject({ ok: false, problem: { code: "INVALID_RESPONSE" } });
    expect(await service.delete("document-id", signal)).toMatchObject({ ok: false, problem: { code: "INVALID_RESPONSE" } });
  });
});
