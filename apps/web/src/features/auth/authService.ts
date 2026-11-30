import { apiFailure } from "../../shared/apiResult";
import type { ApiResult } from "../../shared/apiResult";
import type { ChangePasswordInput, LoginInput } from "./submission";

export type Role = "ADMIN" | "EMPLOYEE";
export type EmployeeStatus = "ACTIVE" | "INACTIVE";

export type UserResponse = {
  id: string;
  tenant_id: string;
  email: string;
  full_name: string;
  role: Role;
  status: EmployeeStatus;
  must_change_password: boolean;
  created_at: string;
  last_login_at: string | null;
};

export type AuthResponse = {
  user: UserResponse;
  tenant: { id: string; name: string; slug: string };
  session_expires_at: string;
};

export type AuthService = {
  me: (signal: AbortSignal) => Promise<ApiResult<AuthResponse>>;
  login: (input: LoginInput) => Promise<ApiResult<AuthResponse>>;
  logout: () => Promise<ApiResult<void>>;
  changePassword: (input: ChangePasswordInput) => Promise<ApiResult<void>>;
};

async function unavailable() {
  return apiFailure(503, "AUTH_NOT_CONNECTED", "Authentication unavailable");
}

export const unavailableAuthService: AuthService = {
  me: async () => apiFailure(401, "UNAUTHENTICATED", "Authentication required"),
  login: unavailable,
  logout: unavailable,
  changePassword: unavailable,
};
