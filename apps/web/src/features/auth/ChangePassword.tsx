import { useState } from "react";
import type { SubmitEvent } from "react";
import { Link } from "react-router";

import { PasswordField } from "./PasswordField";
import { SubmissionNotice } from "./SubmissionNotice";
import {
  fieldValue,
  focusField,
  passwordLength,
  unavailable,
  useAuthSubmission,
} from "./submission";
import type { ChangePasswordInput, SubmitAuth } from "./submission";

type ChangePasswordErrors = Partial<Record<keyof ChangePasswordInput | "confirmation", string>>;

function isPolicyLength(password: string): boolean {
  const length = passwordLength(password);
  return length >= 15 && length <= 128;
}

type ChangePasswordProps = {
  onSubmit?: SubmitAuth<ChangePasswordInput>;
  onBackToSignIn?: () => Promise<void>;
};

export function ChangePassword({ onSubmit = unavailable, onBackToSignIn }: ChangePasswordProps) {
  const [errors, setErrors] = useState<ChangePasswordErrors>({});
  const { pending, result, submit, clearResult } = useAuthSubmission(onSubmit);

  function onFormSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const form = event.currentTarget;
    const fields = new FormData(form);
    const current = fieldValue(fields, "current_password");
    const next = fieldValue(fields, "new_password");
    const confirmation = fieldValue(fields, "confirmation");
    const nextErrors: ChangePasswordErrors = {};

    if (!current) nextErrors.current_password = "Enter your current password.";
    else if (!isPolicyLength(current)) nextErrors.current_password = "Use 15–128 characters.";
    if (!isPolicyLength(next)) nextErrors.new_password = "Use 15–128 characters.";
    if (!confirmation) nextErrors.confirmation = "Confirm your new password.";
    else if (next !== confirmation) nextErrors.confirmation = "The new passwords do not match.";

    setErrors(nextErrors);
    clearResult();
    const firstInvalid = (["current_password", "new_password", "confirmation"] as const).find((name) => nextErrors[name]);
    if (firstInvalid) {
      focusField(form, firstInvalid);
      return;
    }
    void submit({ current_password: current, new_password: next }, form);
  }

  return (
    <>
      <h1 id="auth-heading">Change password</h1>
      <form className="auth-form" aria-labelledby="auth-heading" noValidate onSubmit={onFormSubmit}>
        <fieldset disabled={pending} aria-busy={pending}>
          <PasswordField
            label="Current password" name="current_password" autoComplete="current-password" error={errors.current_password}
          />
          <PasswordField
            label="New password" name="new_password" autoComplete="new-password" error={errors.new_password}
            hint="Use 15–128 characters. Spaces count."
          />
          <PasswordField
            label="Confirm new password" name="confirmation" autoComplete="new-password" error={errors.confirmation}
          />
          <button className="auth-primary" type="submit">{pending ? "Changing password…" : "Change password"}</button>
        </fieldset>
        {(errors.current_password || errors.new_password || errors.confirmation) && (
          <p className="sr-only" role="alert">Review the highlighted fields.</p>
        )}
        {pending && <p className="sr-only" role="status">Changing password.</p>}
        <SubmissionNotice result={result} operation="change-password" />
      </form>
      {onBackToSignIn ? (
        <button className="auth-return" type="button" disabled={pending} onClick={() => void onBackToSignIn()}>
          Back to sign in
        </button>
      ) : <Link className="auth-return" to="/login">Back to sign in</Link>}
    </>
  );
}
