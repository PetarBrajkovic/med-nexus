import { parseAnswer, type AnswerResponse } from "./answer";
import { isRecord, requestApi } from "./api";
import { parseSearchResults, type Evidence } from "./search";

export type HistoryItem = {
  id: string;
  kind: "search" | "answer";
  question: string;
  abstained: boolean;
  created_at: string;
};

export type HistoryList = { items: HistoryItem[]; has_more: boolean };

export type HistoryDetail = HistoryItem & (
  | { kind: "search"; response: { results: Evidence[] } }
  | { kind: "answer"; response: AnswerResponse }
);

function isHistoryItem(value: unknown): value is HistoryItem {
  return isRecord(value) && typeof value.id === "string" && value.id.length > 0
    && (value.kind === "search" || value.kind === "answer") && typeof value.question === "string"
    && typeof value.abstained === "boolean" && typeof value.created_at === "string"
    && Number.isFinite(Date.parse(value.created_at));
}

function requestSignal(signal: AbortSignal) {
  return AbortSignal.any([signal, AbortSignal.timeout(15_000)]);
}

export async function readHistory(request: typeof requestApi, page: number, signal: AbortSignal): Promise<HistoryList> {
  const response = await request(`history?page=${page}&page_size=20`, { signal: requestSignal(signal) });
  const body: unknown = await response.json();
  if (!isRecord(body) || !Array.isArray(body.items) || !body.items.every(isHistoryItem)
      || typeof body.has_more !== "boolean") {
    throw new Error("Invalid history list");
  }
  return { items: body.items, has_more: body.has_more };
}

export async function readHistoryDetail(request: typeof requestApi, id: string, signal: AbortSignal): Promise<HistoryDetail> {
  const response = await request(`history/${encodeURIComponent(id)}`, { signal: requestSignal(signal) });
  const body: unknown = await response.json();
  if (!isHistoryItem(body) || !("response" in body) || body.id !== id) throw new Error("Invalid history entry");
  const { response: saved, ...item } = body;
  return item.kind === "search"
    ? { ...item, kind: "search", response: { results: parseSearchResults(saved) } }
    : { ...item, kind: "answer", response: parseAnswer(saved) };
}

export async function deleteHistoryEntry(request: typeof requestApi, id: string, signal: AbortSignal): Promise<void> {
  const response = await request(`history/${encodeURIComponent(id)}`, { method: "DELETE", signal: requestSignal(signal) });
  if (response.status !== 204) throw new Error("Invalid history deletion response");
}
