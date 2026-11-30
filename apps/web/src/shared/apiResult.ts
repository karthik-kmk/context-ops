export type ProblemDetails = {
  type: string;
  title: string;
  status: number;
  detail: string;
  code: string;
  request_id: string;
  errors?: readonly { field: string; message: string; code: string }[];
};

export type ApiResult<T> = { ok: true; data: T } | { ok: false; problem: ProblemDetails };

export function apiFailure(status: number, code: string, title: string): ApiResult<never> {
  return { ok: false, problem: {
    type: `urn:contextops:problem:${code}`, title, status, detail: title, code, request_id: "",
  } };
}

export async function requestResult<T>(request: () => Promise<ApiResult<T>>): Promise<ApiResult<T>> {
  try {
    return await request();
  } catch {
    return apiFailure(503, "SERVICE_UNAVAILABLE", "Service unavailable");
  }
}
