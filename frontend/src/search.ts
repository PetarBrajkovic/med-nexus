import { apiError, isRecord, nullableText } from "./api";

export type Evidence = {
  document_id: string;
  title: string;
  pmid: string | null;
  url: string | null;
  journal: string | null;
  year: number | null;
  text: string;
  page?: number | null;
  section: string | null;
  score?: number | null;
};

export class SearchRequestError extends Error {
  constructor(readonly code: string, message: string) {
    super(message);
  }
}

function isEvidence(value: unknown): value is Evidence {
  return isRecord(value)
    && typeof value.document_id === "string"
    && typeof value.title === "string"
    && typeof value.text === "string"
    && nullableText(value.pmid)
    && nullableText(value.url)
    && nullableText(value.journal)
    && (value.year === null || Number.isInteger(value.year))
    && (value.page == null
      || (typeof value.page === "number" && Number.isInteger(value.page) && value.page > 0))
    && nullableText(value.section)
    && (value.score == null || Number.isFinite(value.score));
}

export async function searchEvidence(query: string, signal: AbortSignal): Promise<Evidence[]> {
  const response = await fetch("/api/search", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query, top_k: 8 }),
    signal: AbortSignal.any([signal, AbortSignal.timeout(65_000)]),
  });
  const body: unknown = await response.json();
  if (!response.ok) {
    const error = apiError(body);
    if (error) throw new SearchRequestError(error.code, error.message);
    throw new Error("Invalid search error response");
  }
  if (!isRecord(body) || !Array.isArray(body.results) || !body.results.every(isEvidence)) {
    throw new Error("Invalid search results");
  }
  return body.results;
}
