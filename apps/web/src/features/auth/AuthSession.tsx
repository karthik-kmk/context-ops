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
  handleSessionProblem: (problem: ProblemDetails) => boolean;
};

const AuthSession = createContext<AuthSessionValue | null>(null);

function submissionFailure(problem: ProblemDetails): SubmissionResult {
  switch (problem.code) {
    case "INVALID_CREDENTIALS": return { ok: false, error: "invalid_credentials" };
    case "TEMPORARY_PASSWORD_EXPIRED": return { ok: false, error: "temporary_password_expired" };
    case "RATE_LIMITED": return { ok: false, error: "rate_limited" };
    case "AUTH_NOT_CONNECTED": return { ok: false, error: "unavailable" };
    case "INVALID_CSRF": return { ok: false, error: "csrf_expired" };
    case "ORIGIN_DENIED": return { ok: false, error: "origin_denied" };
    default: return { ok: false, error: problem.status >= 500 ? "service_unavailable" : "unknown" };
  }
}

async function readSession(service: AuthService, signal: AbortSignal): Promise<AuthState> {
  const result = await requestResult(() => service.me(signal));
  if (result.ok) return { status: "authenticated", identity: result.data };
  if (result.problem.status === 401) return { status: "unauthenticated" };
  return { status: "error", operation: "initialize" };
}

export function AuthSessionProvider({ service, children }: { service: AuthService; children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: "initializing" });
  const [initialization, setInitialization] = useState(0);
  const mutation = useRef(false);
  const generation = useRef(0);
  const expire = useCallback(() => {
    generation.current++;
    setState({ status: "unauthenticated" });
  }, []);
  const recheck = useCallback(() => {
    if (mutation.current) return;
    generation.current++;
    setState({ status: "initializing" });
    setInitialization((attempt) => attempt + 1);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const version = generation.current;
    void readSession(service, controller.signal).then((result) => {
      if (!controller.signal.aborted && version === generation.current) setState(result);
    });
    return () => controller.abort();
  }, [service, initialization]);

  const refreshRequest = useRef<AbortController | null>(null);
  const refresh = useCallback(() => {
    if (mutation.current) return;
    refreshRequest.current?.abort();
    const controller = new AbortController();
    refreshRequest.current = controller;
    const version = generation.current;
    void readSession(service, controller.signal).then((result) => {
      if (!controller.signal.aborted && version === generation.current) setState(result);
    });
  }, [service]);

  const authenticated = state.status === "authenticated";
  useEffect(() => {
    if (!authenticated) return;
    function onVisibilityChange() {
      if (document.visibilityState === "visible") refresh();
    }
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      refreshRequest.current?.abort();
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [authenticated, refresh]);

  const expiresAt = state.status === "authenticated" ? state.identity.session_expires_at : undefined;
  useEffect(() => {
    if (!expiresAt) return;
    const expiry = Date.parse(expiresAt);
    if (!Number.isFinite(expiry)) return;
    let timeout: ReturnType<typeof setTimeout>;
    function checkExpiry() {
      const remaining = expiry - Date.now();
      if (remaining <= 0 && !mutation.current) expire();
      else timeout = setTimeout(checkExpiry, Math.min(remaining > 0 ? remaining : 1000, 2_147_483_647));
    }
    checkExpiry();
    return () => clearTimeout(timeout);
  }, [expiresAt, expire]);

  async function login(input: LoginInput): Promise<SubmissionResult> {
    if (mutation.current || state.status !== "unauthenticated") return { ok: false, error: "unknown" };
    mutation.current = true;
    const version = ++generation.current;
    try {
      const result = await requestResult(() => service.login(input));
      if (version !== generation.current) return { ok: false, error: "unknown" };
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
    const version = ++generation.current;
    setState({ status: "initializing" });
    try {
      const result = await requestResult(() => service.logout());
      if (version !== generation.current) return;
      if (result.ok || result.problem.status === 401) expire();
      else setState({ status: "error", operation: "logout" });
    } finally {
      mutation.current = false;
    }
  }

  async function changePassword(input: ChangePasswordInput): Promise<SubmissionResult> {
    if (mutation.current || state.status !== "authenticated") return { ok: false, error: "unknown" };
    mutation.current = true;
    const version = ++generation.current;
    try {
      const result = await requestResult(() => service.changePassword(input));
      if (version !== generation.current) return { ok: false, error: "unknown" };
      if (!result.ok) {
        if (result.problem.status === 401 && result.problem.code === "UNAUTHENTICATED") expire();
        return submissionFailure(result.problem);
      }
      expire();
      return { ok: true };
    } finally {
      mutation.current = false;
    }
  }

  function retry() {
    if (state.status !== "error") return;
    if (state.operation === "logout") void logout();
    else recheck();
  }

  const handleSessionProblem = useCallback((problem: ProblemDetails) => {
    if (problem.status === 401) {
      expire();
      return true;
    }
    if (problem.status === 403 && (
      problem.code === "ADMIN_REQUIRED" || problem.code === "PASSWORD_CHANGE_REQUIRED"
    )) {
      refresh();
    }
    return false;
  }, [expire, refresh]);

  return (
    <AuthSession.Provider value={{ state, login, logout, changePassword, retry, handleSessionProblem }}>
      {children}
    </AuthSession.Provider>
  );
}

export function useAuthSession() {
  const session = useContext(AuthSession);
  if (!session) throw new Error("Authentication context is required.");
  return session;
}
