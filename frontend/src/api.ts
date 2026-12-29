export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function nullableText(value: unknown) {
  return value === null || typeof value === "string";
}

export function apiError(body: unknown) {
  if (!isRecord(body) || !isRecord(body.error)) return;
  const { code, message } = body.error;
  if (typeof code === "string" && typeof message === "string" && message.trim()) {
    return { code, message };
  }
}

export class ApiRequestError extends Error {
  constructor(readonly status: number, readonly code?: string, message = `HTTP ${status}`) {
    super(message);
  }
}

export const deniedMessage = "Access denied. The server did not allow this request.";

export async function requestApi(path: string, init: RequestInit = {}): Promise<Response> {
  const response = await fetch(`/api/${path}`, {
    ...init,
    credentials: "same-origin",
    cache: "no-store",
  });
  if (response.ok) return response;
  if (response.status === 401) throw new ApiRequestError(401);
  if (response.status === 403) throw new ApiRequestError(403, undefined, deniedMessage);
  const error = apiError(await response.json().catch(() => undefined));
  throw new ApiRequestError(response.status, error?.code, error?.message);
}
