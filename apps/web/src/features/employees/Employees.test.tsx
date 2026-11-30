import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createIdentityFixture } from "../../../tests/fixtures/identity";
import { apiFailure } from "../../shared/apiResult";
import type { ApiResult } from "../../shared/apiResult";
import { Employees } from "./Employees";
import type { EmployeePage } from "./employeeService";

beforeEach(() => {
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value(this: HTMLDialogElement) { this.open = true; } },
    close: { configurable: true, value(this: HTMLDialogElement) { this.open = false; } },
  });
});

afterEach(() => {
  cleanup();
  Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
  Reflect.deleteProperty(HTMLDialogElement.prototype, "close");
  Reflect.deleteProperty(navigator, "clipboard");
});

function directory() {
  const { employeeService } = createIdentityFixture("admin");
  const onUnauthorized = vi.fn((problem: { status: number }) => problem.status === 401);
  return {
    employeeService, onUnauthorized,
    open() { return render(<Employees service={employeeService} actorId="admin" onSessionProblem={onUnauthorized} />); },
  };
}

async function viewMorgan() {
  const trigger = await screen.findByRole("button", { name: "View Morgan Lee" });
  trigger.focus();
  fireEvent.click(trigger);
  const dialog = screen.getByRole("dialog", { name: "Employee details" });
  const details = within(dialog);
  await details.findByText("employee@example.invalid");
  return details;
}

function applyQuery(value: string) {
  fireEvent.change(screen.getByRole("searchbox", { name: "Search" }), { target: { value } });
  fireEvent.click(screen.getByRole("button", { name: "Apply filters" }));
}

describe("employee directory", () => {
  it("paginates by server cursor and resets cursors on new filters", async () => {
    const fixture = directory();
    const list = vi.spyOn(fixture.employeeService, "list");
    fixture.open();
    expect(screen.getByText("Loading employees…")).toBeTruthy();
    await screen.findByRole("button", { name: "View Morgan Lee" });

    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Page 2")).toBeTruthy();
    await screen.findByRole("button", { name: "View Directory Employee 1" });
    expect(list.mock.calls.at(-1)?.[0].cursor).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    await screen.findByRole("button", { name: "View Morgan Lee" });

    fireEvent.change(screen.getByLabelText("Role"), { target: { value: "EMPLOYEE" } });
    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "ACTIVE" } });
    applyQuery("Morgan");
    await screen.findByRole("button", { name: "View Morgan Lee" });
    expect(list.mock.calls.at(-1)?.[0]).toEqual({
      q: "Morgan", role: "EMPLOYEE", status: "ACTIVE", limit: 20, cursor: undefined,
    });
    expect(screen.queryByRole("button", { name: "View Avery Admin" })).toBeNull();
    expect(screen.getByRole("button", { name: "Next" }).matches(":disabled")).toBe(true);

    applyQuery("no matching employee");
    expect(await screen.findByText("No employees match these filters.")).toBeTruthy();
  });

  it("retries service errors and discards an aborted directory response", async () => {
    const fixture = directory();
    const normal = fixture.employeeService.list;
    let stale!: (result: ApiResult<EmployeePage>) => void;
    const list = vi.spyOn(fixture.employeeService, "list")
      .mockRejectedValueOnce(new Error("internal private data"))
      .mockImplementation((query, signal) => query.q === "stale"
        ? new Promise((resolve) => { stale = resolve; })
        : normal(query, signal));
    fixture.open();
    expect((await screen.findByRole("alert")).textContent).toBe("Employees could not be loaded.");
    expect(screen.queryByText("internal private data")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Retry directory" }));
    expect(await screen.findByRole("button", { name: "View Morgan Lee" })).toBeTruthy();

    applyQuery("stale");
    expect(screen.getByText("Loading employees…")).toBeTruthy();
    const signal = list.mock.calls.at(-1)?.[1];
    applyQuery("Morgan");
    await screen.findByRole("button", { name: "View Morgan Lee" });
    expect(signal?.aborted).toBe(true);
    await act(async () => stale({ ok: true, data: { items: [], next_cursor: null, has_more: false } }));
    expect(screen.getByRole("button", { name: "View Morgan Lee" })).toBeTruthy();
  });

  it("reports an expired session to the account boundary", async () => {
    const fixture = directory();
    vi.spyOn(fixture.employeeService, "list")
      .mockResolvedValue(apiFailure(401, "UNAUTHENTICATED", "Sign in required"));
    fixture.open();
    await waitFor(() => expect(fixture.onUnauthorized).toHaveBeenCalledTimes(1));
  });

  it("validates creation, gates duplicate submission, and clears the temporary password on close", async () => {
    const fixture = directory();
    const create = fixture.employeeService.create;
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    const submit = vi.spyOn(fixture.employeeService, "create")
      .mockImplementation(async (input) => { await pending; return create(input); });
    const copy = vi.fn(async () => undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: copy } });
    fixture.open();
    const trigger = screen.getByRole("button", { name: "Add employee" });
    trigger.focus();
    fireEvent.click(trigger);
    const dialog = within(screen.getByRole("dialog", { name: "Add employee" }));
    expect(document.activeElement).toBe(dialog.getByRole("heading", { name: "Add employee" }));

    fireEvent.click(dialog.getByRole("button", { name: "Create employee" }));
    const name = dialog.getByLabelText("Full name");
    expect(document.activeElement).toBe(name);
    expect(name.getAttribute("aria-invalid")).toBe("true");
    expect(submit).not.toHaveBeenCalled();

    fireEvent.change(name, { target: { value: "  Sam Example  " } });
    fireEvent.change(dialog.getByLabelText("Work email"), { target: { value: "SAM@example.invalid" } });
    fireEvent.submit(dialog.getByRole("form"));
    fireEvent.submit(dialog.getByRole("form"));
    expect(submit).toHaveBeenCalledExactlyOnceWith({ email: "sam@example.invalid", full_name: "Sam Example", role: "EMPLOYEE" });
    expect(dialog.getByRole("button", { name: "Close" }).matches(":disabled")).toBe(true);
    fireEvent(screen.getByRole("dialog"), new Event("cancel", { cancelable: true }));
    expect(screen.getByRole("dialog")).toBeTruthy();

    await act(async () => release());
    const result = within(await screen.findByRole("dialog", { name: "Temporary password" }));
    const secret = result.getByText(/^fixture-temporary-/).textContent!;
    expect(result.getByText(/^Expires /)).toBeTruthy();
    expect(document.activeElement).toBe(result.getByRole("heading", { name: "Temporary password" }));
    fireEvent.click(result.getByRole("button", { name: "Copy temporary password" }));
    expect(await result.findByText("Temporary password copied.")).toBeTruthy();
    expect(copy).toHaveBeenCalledExactlyOnceWith(secret);
    expect(localStorage.length + sessionStorage.length).toBe(0);

    fireEvent.click(result.getByRole("button", { name: "Close" }));
    expect(screen.queryByText(secret)).toBeNull();
    expect(document.activeElement).toBe(trigger);
    expect(await screen.findByRole("button", { name: "View Sam Example" })).toBeTruthy();
  });

  it("confirms role changes, reset, deactivation and reactivation, then refreshes affected rows", async () => {
    const fixture = directory();
    const role = vi.spyOn(fixture.employeeService, "changeRole");
    const reset = vi.spyOn(fixture.employeeService, "resetPassword");
    const deactivate = vi.spyOn(fixture.employeeService, "deactivate");
    const reactivate = vi.spyOn(fixture.employeeService, "reactivate");
    fixture.open();

    let dialog = await viewMorgan();
    fireEvent.click(dialog.getByRole("button", { name: "Change role" }));
    expect(role).not.toHaveBeenCalled();
    dialog = within(screen.getByRole("dialog", { name: "Change role" }));
    fireEvent.change(dialog.getByLabelText("New role"), { target: { value: "ADMIN" } });
    fireEvent.click(dialog.getByRole("button", { name: "Apply role" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const promoted = await screen.findByRole("row", { name: /Morgan Lee/ });
    expect(within(promoted).getByText("Administrator")).toBeTruthy();
    expect(role).toHaveBeenCalledExactlyOnceWith("employee", { role: "ADMIN" });

    dialog = await viewMorgan();
    fireEvent.click(dialog.getByRole("button", { name: "Reset password" }));
    expect(reset).not.toHaveBeenCalled();
    dialog = within(screen.getByRole("dialog", { name: "Reset password" }));
    fireEvent.click(dialog.getByRole("button", { name: "Reset password" }));
    const result = within(await screen.findByRole("dialog", { name: "Temporary password" }));
    const secret = result.getByText(/^fixture-temporary-/).textContent!;
    expect(reset).toHaveBeenCalledExactlyOnceWith("employee");
    fireEvent(screen.getByRole("dialog"), new Event("cancel", { cancelable: true }));
    expect(screen.queryByText(secret)).toBeNull();

    dialog = await viewMorgan();
    fireEvent.click(dialog.getByRole("button", { name: "Deactivate employee" }));
    expect(deactivate).not.toHaveBeenCalled();
    dialog = within(screen.getByRole("dialog", { name: "Deactivate employee" }));
    fireEvent.click(dialog.getByRole("button", { name: "Deactivate" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const inactive = await screen.findByRole("row", { name: /Morgan Lee/ });
    expect(within(inactive).getByText("Inactive")).toBeTruthy();

    dialog = await viewMorgan();
    fireEvent.click(dialog.getByRole("button", { name: "Reactivate employee" }));
    expect(reactivate).not.toHaveBeenCalled();
    dialog = within(screen.getByRole("dialog", { name: "Reactivate employee" }));
    fireEvent.click(dialog.getByRole("button", { name: "Reactivate" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(within(await screen.findByRole("row", { name: /Morgan Lee/ })).getByText("Active")).toBeTruthy();
    expect(deactivate).toHaveBeenCalledExactlyOnceWith("employee");
    expect(reactivate).toHaveBeenCalledExactlyOnceWith("employee");
  });

  it("shows a server conflict, prevents self-management and preserves detail retry", async () => {
    const fixture = directory();
    const original = fixture.employeeService.detail;
    vi.spyOn(fixture.employeeService, "detail")
      .mockResolvedValueOnce(apiFailure(503, "UNAVAILABLE", "Unavailable"))
      .mockImplementation(original);
    vi.spyOn(fixture.employeeService, "deactivate")
      .mockResolvedValue(apiFailure(409, "LAST_ACTIVE_ADMIN", "Server diagnostic"));
    fixture.open();

    fireEvent.click(await screen.findByRole("button", { name: "View Avery Admin" }));
    const self = within(screen.getByRole("dialog", { name: "Employee details" }));
    expect((await self.findByRole("alert")).textContent).toBe("Employee details could not be loaded.");
    fireEvent.click(self.getByRole("button", { name: "Retry details" }));
    expect(await self.findByText("Another administrator can manage your employee access.")).toBeTruthy();
    expect(self.queryByRole("button", { name: "Change role" })).toBeNull();
    expect(self.queryByRole("button", { name: "Reset password" })).toBeNull();
    expect(self.queryByRole("button", { name: "Deactivate employee" })).toBeNull();
    fireEvent.click(self.getByRole("button", { name: "Close" }));

    let other = await viewMorgan();
    fireEvent.click(other.getByRole("button", { name: "Deactivate employee" }));
    other = within(screen.getByRole("dialog", { name: "Deactivate employee" }));
    fireEvent.click(other.getByRole("button", { name: "Deactivate" }));
    expect((await other.findByRole("alert")).textContent).toBe("At least one active administrator is required.");
    expect(other.queryByText("Server diagnostic")).toBeNull();
    expect(other.getByRole("button", { name: "Deactivate" }).matches(":disabled")).toBe(false);
  });
});
