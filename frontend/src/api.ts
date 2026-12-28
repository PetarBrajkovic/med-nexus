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
