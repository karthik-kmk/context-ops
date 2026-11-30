import { apiFailure } from "../../shared/apiResult";
import type { ApiResult, ProblemDetails } from "../../shared/apiResult";
import type { EmployeeStatus, Role, UserResponse } from "../auth/authService";

export type EmployeeQuery = {
  q?: string;
  role?: Role;
  status?: EmployeeStatus;
  limit?: number;
  cursor?: string;
};

export type EmployeePage = { items: UserResponse[]; next_cursor: string | null; has_more: boolean };
export type CreateEmployee = { email: string; full_name: string; role: Role };
export type EmployeeTemporaryPassword = { employee: UserResponse; temporary_password: string; expires_at: string };

export type EmployeeService = {
  list: (query: EmployeeQuery, signal: AbortSignal) => Promise<ApiResult<EmployeePage>>;
  detail: (id: string, signal: AbortSignal) => Promise<ApiResult<UserResponse>>;
  create: (input: CreateEmployee) => Promise<ApiResult<EmployeeTemporaryPassword>>;
  changeRole: (id: string, input: { role: Role }) => Promise<ApiResult<UserResponse>>;
  resetPassword: (id: string) => Promise<ApiResult<EmployeeTemporaryPassword>>;
  deactivate: (id: string) => Promise<ApiResult<UserResponse>>;
  reactivate: (id: string) => Promise<ApiResult<UserResponse>>;
};

async function unavailable() {
  return apiFailure(503, "EMPLOYEE_UNAVAILABLE", "Employee directory unavailable");
}

export const unavailableEmployeeService: EmployeeService = {
  list: unavailable, detail: unavailable, create: unavailable, changeRole: unavailable,
  resetPassword: unavailable, deactivate: unavailable, reactivate: unavailable,
};

export function employeeError(problem: ProblemDetails, fallback: string): string {
  switch (problem.code) {
    case "DUPLICATE_EMAIL": return "An employee with this email already exists.";
    case "LAST_ACTIVE_ADMIN": return "At least one active administrator is required.";
    case "SELF_MANAGEMENT_FORBIDDEN": return "Ask another administrator to make this change.";
    case "EMPLOYEE_NOT_FOUND": return "This employee is no longer available.";
    case "INVALID_CURSOR": return "This page is no longer available. Return to the first page.";
    case "PASSWORD_CHANGE_REQUIRED": return "Change your password to continue.";
    case "ADMIN_REQUIRED": return "Administrator access is required.";
    case "INVALID_CSRF": return "Request verification expired. Confirm the change again.";
    case "ORIGIN_DENIED": return "This address is not allowed to change employees.";
    case "RATE_LIMITED": return "Too many requests. Wait a minute and try again.";
    default: return fallback;
  }
}
