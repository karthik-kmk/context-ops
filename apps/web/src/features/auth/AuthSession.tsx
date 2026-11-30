import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";

import { requestResult } from "../../shared/apiResult";
import type { ProblemDetails } from "../../shared/apiResult";
import type { AuthResponse, AuthService } from "./authService";
import type { ChangePasswordInput, LoginInput, SubmissionResult } from "./submission";

export type AuthState =
  | { status: "initializing" }
  | { status: "unauthenticated" }
  | { status: "authenticated"; identity: AuthResponse }
  | { status: "error"; operation: "initialize" | "logout" };

type AuthSessionValue = {
  state: AuthState;
  login: (input: LoginInput) => Promise<SubmissionResult>;
  logout: () => Promise<void>;
  changePassword: (input: ChangePasswordInput) => Promise<SubmissionResult>;
  retry: () => void;
  expire: () => void;
};

const AuthSession = createContext<AuthSessionValue | null>(null);

function submissionFailure(problem: ProblemDetails): SubmissionResult {
  switch (problem.code) {
    case "INVALID_CREDENTIALS":
      return { ok: false, error: "invalid_credentials" };
    case "TEMPORARY_PASSWORD_EXPIRED":
      return { ok: false, error: "temporary_password_expired" };
    case "RATE_LIMITED":
      return { ok: false, error: "rate_limited" };
    case "AUTH_NOT_CONNECTED":
      return { ok: false, error: "unavailable" };
    default:
      return { ok: false, error: problem.status === 503 ? "service_unavailable" : "unknown" };
  }
}

export function AuthSessionProvider({ service, children }: { service: AuthService; children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: "initializing" });
  const [initialization, setInitialization] = useState(0);
  const mutation = useRef(false);
  const expire = useCallback(() => setState({ status: "unauthenticated" }), []);

  useEffect(() => {
    const controller = new AbortController();
    void requestResult(() => service.me(controller.signal)).then((result) => {
      if (controller.signal.aborted) return;
      if (result.ok) setState({ status: "authenticated", identity: result.data });
      else if (result.problem.status === 401) setState({ status: "unauthenticated" });
      else setState({ status: "error", operation: "initialize" });
    });
    return () => controller.abort();
  }, [service, initialization]);

  async function login(input: LoginInput): Promise<SubmissionResult> {
    if (mutation.current || state.status !== "unauthenticated") return { ok: false, error: "unknown" };
    mutation.current = true;
    try {
      const result = await requestResult(() => service.login(input));
      if (!result.ok) return submissionFailure(result.problem);
      setState({ status: "authenticated", identity: result.data });
      return { ok: true };
    } finally {
      mutation.current = false;
    }
  }

  async function logout() {
    if (mutation.current) return;
    mutation.current = true;
    setState({ status: "initializing" });
    try {
      const result = await requestResult(() => service.logout());
      if (result.ok || result.problem.status === 401) setState({ status: "unauthenticated" });
      else setState({ status: "error", operation: "logout" });
    } finally {
      mutation.current = false;
    }
  }

  async function changePassword(input: ChangePasswordInput): Promise<SubmissionResult> {
    if (mutation.current || state.status !== "authenticated") return { ok: false, error: "unknown" };
    mutation.current = true;
    try {
      const result = await requestResult(() => service.changePassword(input));
      if (!result.ok) {
        if (result.problem.status === 401 && result.problem.code === "UNAUTHENTICATED") {
          setState({ status: "unauthenticated" });
        }
        return submissionFailure(result.problem);
      }
      setState({ status: "unauthenticated" });
      return { ok: true };
    } finally {
      mutation.current = false;
    }
  }

  function retry() {
    if (state.status !== "error") return;
    if (state.operation === "logout") {
      void logout();
      return;
    }
    setState({ status: "initializing" });
    setInitialization((attempt) => attempt + 1);
  }

  return (
    <AuthSession.Provider value={{ state, login, logout, changePassword, retry, expire }}>
      {children}
    </AuthSession.Provider>
  );
}

export function useAuthSession() {
  const session = useContext(AuthSession);
  if (!session) throw new Error("Authentication context is required.");
  return session;
}
