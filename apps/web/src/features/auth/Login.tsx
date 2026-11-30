import { useId, useState } from "react";
import type { SubmitEvent } from "react";

import { PasswordField } from "./PasswordField";
import { SubmissionNotice } from "./SubmissionNotice";
import {
  fieldValue,
  focusField,
  passwordLength,
  unavailable,
  useAuthSubmission,
} from "./submission";
import type { LoginInput, SubmitAuth } from "./submission";

type LoginErrors = Partial<Record<keyof LoginInput, string>>;

export function Login({ onSubmit = unavailable }: { onSubmit?: SubmitAuth<LoginInput> }) {
  const emailId = useId();
  const [errors, setErrors] = useState<LoginErrors>({});
  const { pending, result, submit, clearResult } = useAuthSubmission(onSubmit);

  function onFormSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const form = event.currentTarget;
    const fields = new FormData(form);
    const email = fieldValue(fields, "email").trim();
    const password = fieldValue(fields, "password");
    const nextErrors: LoginErrors = {};
    const emailInput = form.elements.namedItem("email");

    if (!email || email.length > 254 || (emailInput instanceof HTMLInputElement && emailInput.validity.typeMismatch)) {
      nextErrors.email = "Enter a valid work email address.";
    }
    if (!password) nextErrors.password = "Enter your password.";
    else if (passwordLength(password) > 128) nextErrors.password = "Use no more than 128 characters.";

    setErrors(nextErrors);
    clearResult();
    if (nextErrors.email || nextErrors.password) {
      focusField(form, nextErrors.email ? "email" : "password");
      return;
    }
    void submit({ email, password }, form);
  }

  return (
    <>
      <h1 id="auth-heading">Sign in</h1>
      <form className="auth-form" aria-labelledby="auth-heading" noValidate onSubmit={onFormSubmit}>
        <fieldset disabled={pending} aria-busy={pending}>
          <div className="auth-field">
            <label htmlFor={emailId}>Work email</label>
            <input
              id={emailId}
              name="email"
              type="email"
              autoComplete="username"
              placeholder="you@company.com"
              required
              aria-invalid={errors.email ? true : undefined}
              aria-describedby={errors.email ? `${emailId}-error` : undefined}
            />
            {errors.email && <p className="auth-field-error" id={`${emailId}-error`}>{errors.email}</p>}
          </div>
          <PasswordField label="Password" name="password" autoComplete="current-password" error={errors.password} />
          <button className="auth-primary" type="submit">{pending ? "Signing in…" : "Sign in"}</button>
        </fieldset>
        {(errors.email || errors.password) && <p className="sr-only" role="alert">Review the highlighted fields.</p>}
        {pending && <p className="sr-only" role="status">Signing in.</p>}
        <SubmissionNotice result={result} operation="login" />
      </form>
    </>
  );
}
