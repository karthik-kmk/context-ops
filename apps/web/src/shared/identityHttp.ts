import { apiFailure } from "./apiResult";
import type { ApiResult } from "./apiResult";

type Decoder<T> = (response: Response) => Promise<T>;
type Mutation = "POST" | "PATCH" | "DELETE";
type RequestOptions = {
  method?: Mutation;
  body?: object | FormData;
  signal?: AbortSignal;
  csrf?: string;
  accept?: string;
  lastEventId?: string;
  idempotencyKey?: string;
};

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function jsonResponse<T>(isResponse: (value: unknown) => value is T, status = 200): Decoder<T> {
  return async (response) => {
    if (response.status !== status) throw new Error("Unexpected response status");
    const data: unknown = await response.json();
    if (!isResponse(data)) throw new Error("Invalid response");
    return data;
  };
}

export async function noContent(response: Response): Promise<void> {
  if (response.status !== 204) throw new Error("Expected no content");
}

const csrfResponse = jsonResponse((value): value is { csrf_token: string } =>
  isRecord(value) && typeof value.csrf_token === "string" && /^[\x21-\x7e]{1,512}$/.test(value.csrf_token),
);

async function responseProblem(response: Response): Promise<ApiResult<never>> {
  if (response.headers.get("content-type")?.split(";")[0].trim() === "application/problem+json") {
    try {
      const data: unknown = await response.json();
      if (isRecord(data) && typeof data.code === "string" && /^[A-Z][A-Z0-9_]{0,99}$/.test(data.code)) {
        // The UI maps codes to safe messages. Raw server messages never leave this boundary.
        return {
          ok: false,
          problem: {
            type: `urn:contextops:problem:${data.code}`,
            title: "Request failed",
            detail: "Request failed",
            status: response.status,
            code: data.code,
            request_id: typeof data.request_id === "string" && /^[\w.-]{1,64}$/.test(data.request_id)
              ? data.request_id : "",
          },
        };
      }
    } catch {
      // Gateways can return an empty or non-JSON error.
    }
  }

  const code = response.status === 401 ? "UNAUTHENTICATED"
    : response.status === 429 ? "RATE_LIMITED" : "REQUEST_FAILED";
  return apiFailure(response.status, code, "Request failed");
}

export function createIdentityHttp(fetcher: typeof fetch = (...args) => globalThis.fetch(...args)) {
  async function request<T>(
    path: string,
    decode: Decoder<T>,
    { method, body, signal, csrf, lastEventId, accept = "application/json", idempotencyKey }: RequestOptions = {},
  ): Promise<ApiResult<T>> {
    const headers = new Headers({ Accept: `${accept}, application/problem+json` });
    if (lastEventId) headers.set("Last-Event-ID", lastEventId);
    const multipart = body instanceof FormData;
    if (body !== undefined && !multipart) headers.set("Content-Type", "application/json");
    if (csrf !== undefined) headers.set("X-CSRF-Token", csrf);
    if (idempotencyKey !== undefined) headers.set("Idempotency-Key", idempotencyKey);

    let response: Response;
    try {
      response = await fetcher(`/api/v1${path}`, {
        method: method ?? "GET",
        headers,
        body: multipart ? body : body === undefined ? undefined : JSON.stringify(body),
        signal,
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
      });
    } catch {
      return apiFailure(503, "SERVICE_UNAVAILABLE", "Service unavailable");
    }

    if (!response.ok) return responseProblem(response);
    try {
      return { ok: true, data: await decode(response) };
    } catch {
      return apiFailure(502, "INVALID_RESPONSE", "Unexpected service response");
    }
  }

  return {
    get<T>(path: string, decode: Decoder<T>, signal: AbortSignal, accept?: string, lastEventId?: string) {
      return request(path, decode, { signal, accept, lastEventId });
    },
    async mutate<T>(
      method: Mutation, path: string, decode: Decoder<T>, body?: object | FormData,
      { signal, idempotencyKey }: Pick<RequestOptions, "signal" | "idempotencyKey"> = {},
    ): Promise<ApiResult<T>> {
      // Read the server's current cookie-bound token just before each mutation.
      const csrf = await request("/auth/csrf", csrfResponse, { signal });
      if (signal?.aborted) return apiFailure(503, "SERVICE_UNAVAILABLE", "Request cancelled");
      if (!csrf.ok) return csrf;
      return request(path, decode, { method, body, signal, idempotencyKey, csrf: csrf.data.csrf_token });
    },
  };
}

export type IdentityHttp = ReturnType<typeof createIdentityHttp>;
