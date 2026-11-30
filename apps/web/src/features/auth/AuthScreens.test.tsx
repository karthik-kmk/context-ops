import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ChangePassword } from "./ChangePassword";
import { Login } from "./Login";
import type { ChangePasswordInput, LoginInput, SubmissionResult, SubmitAuth } from "./submission";

afterEach(cleanup);

function input(label: string): HTMLInputElement {
  return screen.getByLabelText(label) as HTMLInputElement;
}

function fill(label: string, value: string) {
  fireEvent.change(input(label), { target: { value } });
}

function deferredSubmission() {
  let resolve!: (result: SubmissionResult) => void;
  const promise = new Promise<SubmissionResult>((finish) => { resolve = finish; });
  return { promise, resolve };
}

describe("login", () => {
  it("associates errors with invalid controls and focuses the first invalid field", () => {
    const submit = vi.fn<SubmitAuth<LoginInput>>();
    render(<Login onSubmit={submit} />);

    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    const email = input("Work email");
    const password = input("Password");
    expect(document.activeElement).toBe(email);
    expect(email.getAttribute("aria-invalid")).toBe("true");
    expect(document.getElementById(email.getAttribute("aria-describedby")!)?.textContent)
      .toBe("Enter a valid work email address.");
    expect(password.getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByRole("alert").textContent).toBe("Review the highlighted fields.");
    expect(submit).not.toHaveBeenCalled();

    fill("Work email", "malformed-address");
    fill("Password", "  valid password phrase  ");
    fireEvent.submit(screen.getByRole("form"));
    expect(email.getAttribute("aria-invalid")).toBe("true");
    expect(submit).not.toHaveBeenCalled();

    fill("Work email", "employee@example.invalid");
    fill("Password", "x".repeat(129));
    fireEvent.submit(screen.getByRole("form"));
    expect(document.activeElement).toBe(password);
    expect(screen.getByText("Use no more than 128 characters.")).toBeTruthy();
    expect(submit).not.toHaveBeenCalled();
  });

  it("uses a focusable button to toggle visibility without submitting the form", () => {
    const submit = vi.fn<SubmitAuth<LoginInput>>();
    render(<Login onSubmit={submit} />);

    const password = input("Password");
    const show = screen.getByRole("button", { name: "Show password" }) as HTMLButtonElement;
    show.focus();
    expect(document.activeElement).toBe(show);
    expect(show.tabIndex).toBe(0);
    expect(show.type).toBe("button");
    expect(show.getAttribute("aria-controls")).toBe(password.id);
    fireEvent.click(show);
    expect(password.type).toBe("text");

    fireEvent.click(screen.getByRole("button", { name: "Hide password" }));
    expect(password.type).toBe("password");
    expect(submit).not.toHaveBeenCalled();
  });

  it("gates duplicates during an in-flight submission and clears fields on success", async () => {
    const request = deferredSubmission();
    const submit = vi.fn<SubmitAuth<LoginInput>>(() => request.promise);
    render(<Login onSubmit={submit} />);

    const password = "  a password with spaces  ";
    fill("Work email", " employee@example.invalid ");
    fill("Password", password);
    const form = screen.getByRole("form");
    fireEvent.submit(form);
    fireEvent.submit(form);

    expect(submit).toHaveBeenCalledExactlyOnceWith({ email: "employee@example.invalid", password });
    expect(input("Password").matches(":disabled")).toBe(true);
    expect(screen.getByRole("button", { name: "Signing in…" }).matches(":disabled")).toBe(true);
    expect(screen.getByRole("status").textContent).toBe("Signing in.");

    await act(async () => request.resolve({ ok: true }));

    expect(screen.getByRole("status").textContent).toBe("Signed in successfully.");
    expect(input("Password").value).toBe("");
    expect(input("Work email").value).toBe("");
    expect(screen.getByRole("button", { name: "Sign in" }).matches(":disabled")).toBe(false);
  });

  it("shows safe error messages and allows retry", async () => {
    const submit = vi.fn<SubmitAuth<LoginInput>>()
      .mockResolvedValueOnce({ ok: false, error: "invalid_credentials" })
      .mockRejectedValueOnce(new Error("provider exception with private content"));
    render(<Login onSubmit={submit} />);

    fill("Work email", "employee@example.invalid");
    fill("Password", "a password with spaces");
    fireEvent.submit(screen.getByRole("form"));
    expect((await screen.findByRole("alert")).textContent).toBe("The email or password is incorrect.");

    fireEvent.submit(screen.getByRole("form"));
    expect((await screen.findByRole("alert")).textContent).toBe("Sign-in failed. Try again.");
    expect(screen.queryByText("provider exception with private content")).toBeNull();
    expect(submit).toHaveBeenCalledTimes(2);
  });
});

describe("change password", () => {
  function renderChange(onSubmit: SubmitAuth<ChangePasswordInput>) {
    return render(<MemoryRouter><ChangePassword onSubmit={onSubmit} /></MemoryRouter>);
  }

  it("renders field labels and policy guidance and blocks mismatched or out-of-range credentials", () => {
    const submit = vi.fn<SubmitAuth<ChangePasswordInput>>();
    renderChange(submit);

    const next = input("New password");
    const confirmation = input("Confirm new password");
    const hint = document.getElementById(next.getAttribute("aria-describedby")!);
    expect(hint?.textContent).toBe("Use 15–128 characters. Spaces count.");
    expect(input("Current password").autocomplete).toBe("current-password");
    expect(next.autocomplete).toBe("new-password");
    fireEvent.submit(screen.getByRole("form"));
    expect(screen.getByText("Enter your current password.")).toBeTruthy();
    expect(screen.getByText("Confirm your new password.")).toBeTruthy();

    fill("Current password", "current password phrase");
    fill("New password", "a new password phrase ");
    fill("Confirm new password", "a new password phrase");
    fireEvent.submit(screen.getByRole("form"));

    expect(document.activeElement).toBe(confirmation);
    expect(document.getElementById(confirmation.getAttribute("aria-describedby")!)?.textContent)
      .toBe("The new passwords do not match.");
    expect(submit).not.toHaveBeenCalled();

    const tooLong = "🙂".repeat(129);
    fill("New password", tooLong);
    fill("Confirm new password", tooLong);
    fireEvent.submit(screen.getByRole("form"));
    expect(document.activeElement).toBe(next);
    expect(next.getAttribute("aria-invalid")).toBe("true");
    expect(submit).not.toHaveBeenCalled();
  });

  it("submits only API fields and preserves spaces and Unicode code points", async () => {
    const request = deferredSubmission();
    const submit = vi.fn<SubmitAuth<ChangePasswordInput>>(() => request.promise);
    renderChange(submit);

    const current = "  current password phrase  ";
    const next = "🙂".repeat(128);
    fill("Current password", current);
    fill("New password", next);
    fill("Confirm new password", next);
    const form = screen.getByRole("form");
    fireEvent.submit(form);
    fireEvent.submit(form);

    expect(submit).toHaveBeenCalledExactlyOnceWith({ current_password: current, new_password: next });
    expect(screen.getByRole("button", { name: "Changing password…" }).matches(":disabled")).toBe(true);

    await act(async () => request.resolve({ ok: true }));

    expect(screen.getByRole("status").textContent).toBe("Password changed. Sign in again with your new password.");
    expect(input("Current password").value).toBe("");
    expect(input("New password").value).toBe("");
    expect(input("Confirm new password").value).toBe("");
    expect(screen.getByRole("link", { name: "Back to sign in" }).getAttribute("href")).toBe("/login");
  });

  it("reports rejection of the current password and clears the pending state", async () => {
    const submit = vi.fn<SubmitAuth<ChangePasswordInput>>().mockResolvedValue({ ok: false, error: "invalid_credentials" });
    renderChange(submit);

    fill("Current password", "current password phrase");
    fill("New password", "replacement password phrase");
    fill("Confirm new password", "replacement password phrase");
    fireEvent.submit(screen.getByRole("form"));

    expect((await screen.findByRole("alert")).textContent).toBe("The current password is incorrect.");
    expect(screen.getByRole("button", { name: "Change password" }).matches(":disabled")).toBe(false);
  });
});
