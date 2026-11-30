import { isRecord, jsonResponse, noContent } from "../../shared/identityHttp";
import type { IdentityHttp } from "../../shared/identityHttp";
import type { AuthResponse, AuthService, UserResponse } from "./authService";

export function isTimestamp(value: unknown): value is string {
  return typeof value === "string" && Number.isFinite(Date.parse(value));
}

export function isUserResponse(value: unknown): value is UserResponse {
  return isRecord(value)
    && typeof value.id === "string"
    && typeof value.tenant_id === "string"
    && typeof value.email === "string"
    && typeof value.full_name === "string"
    && (value.role === "ADMIN" || value.role === "EMPLOYEE")
    && (value.status === "ACTIVE" || value.status === "INACTIVE")
    && typeof value.must_change_password === "boolean"
    && isTimestamp(value.created_at)
    && (value.last_login_at === null || isTimestamp(value.last_login_at));
}

function isAuthResponse(value: unknown): value is AuthResponse {
  return isRecord(value) && isUserResponse(value.user) && value.user.status === "ACTIVE"
    && isRecord(value.tenant) && value.tenant.id === value.user.tenant_id
    && typeof value.tenant.name === "string" && typeof value.tenant.slug === "string"
    && isTimestamp(value.session_expires_at);
}

const authResponse = jsonResponse(isAuthResponse);

export function createAuthHttpService(http: IdentityHttp): AuthService {
  return {
    me: (signal) => http.get("/auth/me", authResponse, signal),
    login: (input) => http.mutate("POST", "/auth/login", authResponse, {
      email: input.email, password: input.password,
    }),
    logout: () => http.mutate("POST", "/auth/logout", noContent),
    changePassword: (input) => http.mutate("POST", "/auth/change-password", noContent, {
      current_password: input.current_password, new_password: input.new_password,
    }),
  };
}
