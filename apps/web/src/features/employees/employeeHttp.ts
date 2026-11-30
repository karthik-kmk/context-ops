import { isRecord, jsonResponse } from "../../shared/identityHttp";
import type { IdentityHttp } from "../../shared/identityHttp";
import { isTimestamp, isUserResponse } from "../auth/authHttp";
import type { EmployeePage, EmployeeService, EmployeeTemporaryPassword } from "./employeeService";

const userResponse = jsonResponse(isUserResponse);
const pageResponse = jsonResponse((data): data is EmployeePage =>
  isRecord(data) && Array.isArray(data.items) && data.items.every(isUserResponse)
    && (data.next_cursor === null || typeof data.next_cursor === "string")
    && typeof data.has_more === "boolean",
);

function isTemporaryPasswordResponse(data: unknown): data is EmployeeTemporaryPassword {
  return isRecord(data) && isUserResponse(data.employee)
    && typeof data.temporary_password === "string" && data.temporary_password.length > 0
    && isTimestamp(data.expires_at);
}

const createdEmployee = jsonResponse(isTemporaryPasswordResponse, 201);
const resetEmployee = jsonResponse(isTemporaryPasswordResponse);

function employeePath(id: string) {
  return `/employees/${encodeURIComponent(id)}`;
}

export function createEmployeeHttpService(http: IdentityHttp): EmployeeService {
  return {
    list(query, signal) {
      const parameters = new URLSearchParams();
      if (query.q) parameters.set("q", query.q);
      if (query.role) parameters.set("role", query.role);
      if (query.status) parameters.set("status", query.status);
      if (query.limit !== undefined) parameters.set("limit", String(query.limit));
      if (query.cursor !== undefined) parameters.set("cursor", query.cursor);
      const search = parameters.toString();
      return http.get(search ? `/employees?${search}` : "/employees", pageResponse, signal);
    },
    detail: (id, signal) => http.get(employeePath(id), userResponse, signal),
    create: (input) => http.mutate("POST", "/employees", createdEmployee, {
      email: input.email, full_name: input.full_name, role: input.role,
    }),
    changeRole: (id, { role }) => http.mutate("PATCH", `${employeePath(id)}/role`, userResponse, { role }),
    resetPassword: (id) => http.mutate("POST", `${employeePath(id)}/reset-password`, resetEmployee),
    deactivate: (id) => http.mutate("POST", `${employeePath(id)}/deactivate`, userResponse),
    reactivate: (id) => http.mutate("POST", `${employeePath(id)}/reactivate`, userResponse),
  };
}
