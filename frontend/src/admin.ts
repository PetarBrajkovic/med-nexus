import { isRecord, requestApi } from "./api";

export type AdminUser = { id: string; email: string; role: "user" | "admin" };
export type AdminDocument = { id: string; title: string; source: "pdf" | "pubmed" };

async function readList<T>(api: typeof requestApi, signal: AbortSignal, name: "users" | "documents",
  valid: (row: unknown) => row is T): Promise<T[]> {
  const response = await api(`admin/${name}`, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(15_000)]),
  });
  const body: unknown = await response.json();
  const rows: unknown = isRecord(body) ? body[name] : undefined;
  if (!Array.isArray(rows) || !rows.every(valid)) throw new Error(`Invalid admin ${name} response`);
  return rows;
}

function isUser(row: unknown): row is AdminUser {
  return isRecord(row) && typeof row.id === "string" && /^\d+$/.test(row.id) &&
    typeof row.email === "string" && Boolean(row.email.trim()) &&
    (row.role === "user" || row.role === "admin");
}

function isDocument(row: unknown): row is AdminDocument {
  return isRecord(row) && typeof row.id === "string" &&
    /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(row.id) && typeof row.title === "string" &&
    (row.source === "pdf" || row.source === "pubmed");
}

export function readAdminUsers(api: typeof requestApi, signal: AbortSignal) {
  return readList(api, signal, "users", isUser);
}

export function readAdminDocuments(api: typeof requestApi, signal: AbortSignal) {
  return readList(api, signal, "documents", isDocument);
}

async function change(api: typeof requestApi, signal: AbortSignal, method: "POST" | "DELETE", path: string) {
  const response = await api(`admin/${path}`, {
    method, signal: AbortSignal.any([signal, AbortSignal.timeout(90_000)]),
  });
  if (response.status !== 204) throw new Error("Unexpected admin update response");
}

export function promoteUser(api: typeof requestApi, signal: AbortSignal, id: string) {
  return change(api, signal, "POST", `users/${encodeURIComponent(id)}/promote`);
}

export function deleteDocument(api: typeof requestApi, signal: AbortSignal, id: string) {
  return change(api, signal, "DELETE", `documents/${encodeURIComponent(id)}`);
}
