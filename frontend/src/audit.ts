import { isRecord, nullableText, type requestApi } from "./api";

type AuditItem = {
  id: string;
  action: string;
  actor_user_id: string | null;
  target_type: string | null;
  target_id: string | null;
  created_at: string;
};

export type AuditList = { items: AuditItem[]; has_more: boolean };

function isAuditItem(value: unknown): value is AuditItem {
  return isRecord(value) && typeof value.id === "string" && value.id.length > 0
    && typeof value.action === "string" && value.action.length > 0
    && nullableText(value.actor_user_id) && nullableText(value.target_type) && nullableText(value.target_id)
    && typeof value.created_at === "string" && Number.isFinite(Date.parse(value.created_at));
}

export async function readAudit(api: typeof requestApi, page: number, signal: AbortSignal): Promise<AuditList> {
  const response = await api(`audit?page=${page}&page_size=20`, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(15_000)]),
  });
  const body: unknown = await response.json();
  if (!isRecord(body) || !Array.isArray(body.items) || !body.items.every(isAuditItem)
      || typeof body.has_more !== "boolean") {
    throw new Error("Invalid audit list");
  }
  const items = body.items.map(({ id, action, actor_user_id, target_type, target_id, created_at }) => (
    { id, action, actor_user_id, target_type, target_id, created_at }
  ));
  return { items, has_more: body.has_more };
}
