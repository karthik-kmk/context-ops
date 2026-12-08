import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createDocumentFixture } from "../../../tests/fixtures/documents";
import { createIdentityFixture, fixturePassword } from "../../../tests/fixtures/identity";
import type { FixtureAccount } from "../../../tests/fixtures/identity";
import { App } from "../../app/App";
import { apiFailure } from "../../shared/apiResult";
import type { ApiResult } from "../../shared/apiResult";
import { createIdentityHttp } from "../../shared/identityHttp";
import { createDocumentHttpService } from "./documentHttp";
import type { DocumentRecord, DocumentService, Page } from "./documentService";

function fixture(account: FixtureAccount = "admin") {
  const identity = createIdentityFixture(account);
  return { ...identity, documentService: createDocumentFixture(identity.authService.me) };
}

function open(path: string, services = fixture(), documentService: DocumentService = services.documentService) {
  return render(<MemoryRouter initialEntries={[path]}>
    <App {...services} documentService={documentService} />
  </MemoryRouter>);
}

function click(name: string) {
  fireEvent.click(screen.getByRole("button", { name }));
}

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

function choose(file: File) {
  fireEvent.change(screen.getByLabelText("PDF file"), { target: { files: [file] } });
}

beforeEach(() => {
  vi.stubGlobal("matchMedia", () => ({
    matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  }));
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value(this: HTMLDialogElement) { this.open = true; } },
    close: { configurable: true, value(this: HTMLDialogElement) { this.open = false; } },
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
  Reflect.deleteProperty(HTMLDialogElement.prototype, "close");
});

describe("Knowledge Library", () => {
  it("filters, paginates and filters private documents by owner", async () => {
    open("/knowledge");
    await screen.findByRole("table");
    click("Next");
    await screen.findByText("Page 2");
    await screen.findByRole("link", { name: "Operations handbook" });
    click("Previous");
    await screen.findByRole("table");
    change("Search by name", "supplier");
    change("Status", "FAILED");
    click("Apply filters");
    await screen.findByRole("link", { name: "Supplier onboarding" });
    expect(screen.queryByRole("link", { name: "Operations handbook" })).toBeNull();
    expect(screen.getByText("Page 1")).toBeTruthy();
    click("Private");
    await screen.findByText("No documents match this view.");
    change("Search by name", "");
    change("Status", "");
    click("Apply filters");
    await screen.findByRole("link", { name: "Avery's private notes" });
    expect(screen.queryByRole("link", { name: "Morgan's private notes" })).toBeNull();
    click("Upload PDF");
    expect(within(screen.getByRole("dialog")).getByRole("option", { name: "Company" })).toBeTruthy();
  });

  it("limits employee controls and maintains the mandatory password guard", async () => {
    const employee = fixture("employee");
    const rendered = open("/knowledge/fixture-retention", employee);
    await screen.findByRole("heading", { name: "Records retention" });
    expect(screen.getByRole("button", { name: "Download PDF" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Reindex" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    fireEvent.click(screen.getByRole("link", { name: "Knowledge Library" }));
    click("Upload PDF");
    expect(within(screen.getByRole("dialog")).queryByRole("option", { name: "Company" })).toBeNull();
    rendered.unmount();
    open("/knowledge/fixture-retention", fixture("mandatory"));
    await screen.findByRole("heading", { name: /change.*password/i });
    expect(screen.queryByRole("link", { name: "Knowledge" })).toBeNull();
  });

  it("validates PDFs, blocks duplicate uploads and keeps an unchanged retry key", async () => {
    const services = fixture();
    let release: (result: ApiResult<never>) => void = () => { throw new Error("Upload not started"); };
    const upload = vi.fn<DocumentService["upload"]>()
      .mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }))
      .mockImplementation(services.documentService.upload);
    open("/knowledge", services, { ...services.documentService, upload });
    await screen.findByRole("heading", { name: "Knowledge Library" });
    click("Upload PDF");
    click("Upload document");
    expect(screen.getByRole("alert").textContent).toContain("Choose a PDF");
    choose(new File(["text"], "invalid.txt", { type: "text/plain" }));
    click("Upload document");
    expect(screen.getByRole("alert").textContent).toContain("Choose a PDF");
    const oversized = new File(["%PDF"], "large.pdf", { type: "application/pdf" });
    Object.defineProperty(oversized, "size", { value: 25_000_001 });
    choose(oversized);
    click("Upload document");
    expect(screen.getByRole("alert").textContent).toContain("25 MB");
    expect(upload).not.toHaveBeenCalled();
    choose(new File(["%PDF"], "review.pdf", { type: "application/pdf" }));
    change("Name", "Review PDF");
    const form = screen.getByRole("button", { name: "Upload document" }).closest("form")!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(upload).toHaveBeenCalledTimes(1);
    expect((screen.getByRole("button", { name: "Uploading…" }) as HTMLButtonElement).disabled).toBe(true);
    await act(async () => release(apiFailure(503, "SERVICE_UNAVAILABLE", "Uncertain")));
    expect(screen.getByRole("alert").textContent).toContain("could not be confirmed");
    click("Upload document");
    await screen.findByText(/upload accepted/i);
    expect(screen.getByRole("button", { name: "Company" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByRole("link", { name: "View uploaded document" })).toBeTruthy();
    click("Private");
    await screen.findByRole("link", { name: "Review PDF" });
    expect(upload.mock.calls[0][1]).toBe(upload.mock.calls[1][1]);
  });

  it("shows active and latest states separately, with version pagination", async () => {
    const rendered = open("/knowledge/fixture-handbook");
    await screen.findByRole("heading", { name: "Operations handbook" });
    expect(screen.getByText("Version 1 · Ready")).toBeTruthy();
    expect(screen.getByText("Version 2 · Processing")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Reindex" })).toBeNull();
    rendered.unmount();
    open("/knowledge/fixture-retention");
    await screen.findByText("Version 7", { exact: true });
    click("Next");
    await screen.findByText("Version 1", { exact: true });
    expect(screen.queryByText("Version 7", { exact: true })).toBeNull();
  });

  it("recovers from failed retry and requires confirmed deletion", async () => {
    const services = fixture();
    const retry = vi.fn<DocumentService["retry"]>()
      .mockResolvedValueOnce(apiFailure(503, "SERVICE_UNAVAILABLE", "Unconfirmed"))
      .mockImplementation(services.documentService.retry);
    const remove = vi.fn<DocumentService["delete"]>()
      .mockResolvedValueOnce(apiFailure(503, "SERVICE_UNAVAILABLE", "Unconfirmed"))
      .mockImplementation(services.documentService.delete);
    open("/knowledge/fixture-vendor", services, { ...services.documentService, retry, delete: remove });
    await screen.findByRole("button", { name: "Retry ingestion" });
    click("Retry ingestion");
    await screen.findByText(/request could not be confirmed/i);
    click("Retry ingestion");
    await screen.findByText("Retry accepted.");
    await screen.findByText("Version 1 · Pending");
    expect(retry.mock.calls[0][1]).toBe(retry.mock.calls[1][1]);
    click("Delete");
    expect(remove).not.toHaveBeenCalled();
    click("Confirm delete");
    await screen.findByText(/deletion could not be confirmed/i);
    expect(screen.getByRole("dialog")).toBeTruthy();
    click("Confirm delete");
    await screen.findByRole("heading", { name: "Knowledge Library" });
    expect(remove).toHaveBeenCalledTimes(2);
  });

  it("downloads the selected version and preserves the active version after reindex", async () => {
    const services = fixture();
    const download = vi.fn(services.documentService.download);
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", class extends URL {
      static createObjectURL = vi.fn(() => "blob:fixture");
      static revokeObjectURL = revokeObjectURL;
    });
    const clickDownload = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      open("/knowledge/fixture-retention", services, { ...services.documentService, download });
      fireEvent.click(await screen.findByRole("button", { name: "Download version 6" }));
      await waitFor(() => expect(revokeObjectURL).toHaveBeenCalledWith("blob:fixture"));
      expect(download).toHaveBeenCalledWith("fixture-retention", "fixture-retention-v6", expect.any(AbortSignal));
      expect(clickDownload).toHaveBeenCalledTimes(1);
      click("Reindex");
      await screen.findByText("Reindex accepted.");
      await screen.findByText("Version 8 · Pending");
      expect(screen.getByText("Version 7 · Ready")).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Reindex" })).toBeNull();
    } finally {
      clickDownload.mockRestore();
    }
  });

  it("recovers an unavailable list and ignores a stale result on scope change", async () => {
    const services = fixture();
    let resolveOld: (data: ApiResult<Page<DocumentRecord>>) => void = () => { throw new Error("Read not started"); };
    const list = vi.fn<DocumentService["list"]>()
      .mockResolvedValueOnce(apiFailure(503, "SERVICE_UNAVAILABLE", "Unconfirmed"))
      .mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }))
      .mockImplementation(services.documentService.list);
    open("/knowledge", services, { ...services.documentService, list });
    await screen.findByRole("alert");
    click("Retry documents");
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
    click("Private");
    await screen.findByRole("link", { name: "Avery's private notes" });
    expect(list.mock.calls[1][1].aborted).toBe(true);
    await act(async () => resolveOld(apiFailure(503, "SERVICE_UNAVAILABLE", "Old failure")));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("clears private state on account change and hides inaccessible details", async () => {
    open("/knowledge");
    await screen.findByRole("heading", { name: "Knowledge Library" });
    click("Private");
    await screen.findByRole("link", { name: "Avery's private notes" });
    click("Sign out");
    await screen.findByLabelText("Work email");
    expect(screen.queryByText("Avery's private notes")).toBeNull();
    change("Work email", "employee@example.invalid");
    change("Password", fixturePassword);
    click("Sign in");
    await screen.findByRole("link", { name: "Knowledge" });
    fireEvent.click(screen.getByRole("link", { name: "Knowledge" }));
    click("Private");
    await screen.findByRole("link", { name: "Morgan's private notes" });
    expect(screen.queryByText("Avery's private notes")).toBeNull();
    cleanup();
    open("/knowledge/fixture-admin-private", fixture("employee"));
    await screen.findByText("This document is unavailable.");
    expect(screen.queryByText("Avery's private notes")).toBeNull();
  });

  it("reports unavailable production document handlers without fixture data", async () => {
    const services = fixture();
    render(<MemoryRouter initialEntries={["/knowledge"]}><App authService={services.authService} /></MemoryRouter>);
    await screen.findByText("Knowledge Library is temporarily unavailable.");
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("refreshes the scoped HTTP list after deletion and preserves its filters", async () => {
    const services = fixture();
    const listQueries: URLSearchParams[] = [];
    let deleted = false;
    const documentId = "fixture-admin-private";
    const fetcher = vi.fn<typeof fetch>(async (input, options) => {
      const url = new URL(String(input), "http://127.0.0.1:5173");
      const signal = options?.signal ?? new AbortController().signal;
      switch (url.pathname) {
        case "/api/v1/auth/csrf": return Response.json({ csrf_token: "delete-csrf" });
        case "/api/v1/documents": {
          listQueries.push(url.searchParams);
          const result = await services.documentService.list({
            visibility: url.searchParams.get("visibility") === "PRIVATE" ? "PRIVATE" : "COMPANY",
            q: url.searchParams.get("q") ?? "",
            limit: 10,
          }, signal);
          if (!result.ok) throw new Error("Unexpected list problem");
          return Response.json(deleted ? { items: [], has_more: false, next_cursor: null } : result.data);
        }
        case `/api/v1/documents/${documentId}/versions`:
          return Response.json({ items: [], has_more: false, next_cursor: null });
        case `/api/v1/documents/${documentId}`: {
          if (options?.method === "DELETE") {
            expect(new Headers(options.headers).get("X-CSRF-Token")).toBe("delete-csrf");
            deleted = true;
            return new Response(null, { status: 204 });
          }
          const result = await services.documentService.get(documentId, signal);
          if (!result.ok) throw new Error("Unexpected detail problem");
          return Response.json(result.data);
        }
        default: throw new Error("Unexpected path");
      }
    });
    open("/knowledge", services, createDocumentHttpService(createIdentityHttp(fetcher)));
    await screen.findByRole("heading", { name: "Knowledge Library" });
    click("Private");
    change("Search by name", "Avery");
    change("Status", "READY");
    click("Apply filters");
    fireEvent.click(await screen.findByRole("link", { name: "Avery's private notes" }));
    await screen.findByRole("heading", { name: "Avery's private notes" });
    click("Delete");
    click("Confirm delete");
    await screen.findByText("No documents match this view.");
    expect(Object.fromEntries(listQueries.at(-1)!)).toEqual({ visibility: "PRIVATE", limit: "10", q: "Avery", status: "READY" });
    expect((screen.getByLabelText("Search by name") as HTMLInputElement).value).toBe("Avery");
    expect((screen.getByLabelText("Status") as HTMLSelectElement).value).toBe("READY");
    expect(screen.queryByText("Avery's private notes")).toBeNull();
  });

  it("clears the protected library on a real HTTP session-expiry response", async () => {
    const services = fixture();
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(Response.json({
      code: "UNAUTHENTICATED", detail: "private server diagnostic",
    }, { status: 401, headers: { "Content-Type": "application/problem+json" } }));
    open("/knowledge", services, createDocumentHttpService(createIdentityHttp(fetcher)));
    await screen.findByLabelText("Work email");
    expect(screen.queryByRole("heading", { name: "Knowledge Library" })).toBeNull();
    expect(screen.queryByText("private server diagnostic")).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
});
