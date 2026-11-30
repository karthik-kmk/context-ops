import { useRef, useState } from "react";

export type LoginInput = { email: string; password: string };
export type ChangePasswordInput = { current_password: string; new_password: string };

type SubmissionError =
  | "invalid_credentials"
  | "temporary_password_expired"
  | "rate_limited"
  | "unavailable"
  | "service_unavailable"
  | "csrf_expired"
  | "origin_denied"
  | "unknown";

export type SubmissionResult = { ok: true } | { ok: false; error: SubmissionError };
export type SubmitAuth<Input> = (input: Input) => Promise<SubmissionResult>;

export async function unavailable(): Promise<SubmissionResult> {
  return { ok: false, error: "unavailable" };
}

export function useAuthSubmission<Input>(onSubmit: SubmitAuth<Input>) {
  const inFlight = useRef(false);
  const [pending, setPending] = useState(false);
  const [result, setResult] = useState<SubmissionResult | null>(null);

  async function submit(input: Input, form: HTMLFormElement) {
    if (inFlight.current) return;
    inFlight.current = true;
    setResult(null);
    setPending(true);

    try {
      const response = await onSubmit(input);
      if (response.ok) form.reset();
      setResult(response);
    } catch {
      setResult({ ok: false, error: "unknown" });
    } finally {
      inFlight.current = false;
      setPending(false);
    }
  }

  return { pending, result, submit, clearResult: () => setResult(null) };
}

export function fieldValue(fields: FormData, name: string): string {
  const value = fields.get(name);
  return typeof value === "string" ? value : "";
}

export function focusField(form: HTMLFormElement, name: string) {
  const field = form.elements.namedItem(name);
  if (field instanceof HTMLElement) field.focus();
}

export function passwordLength(value: string): number {
  return [...value].length;
}
