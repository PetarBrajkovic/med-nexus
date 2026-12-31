import { isRecord, nullableText, requestApi } from "./api";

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

export function parseSearchResults(body: unknown): Evidence[] {
  if (!isRecord(body) || !Array.isArray(body.results) || !body.results.every(isEvidence)) {
    throw new Error("Invalid search results");
  }
  return body.results;
}

export async function searchEvidence(request: typeof requestApi, query: string, signal: AbortSignal): Promise<Evidence[]> {
  const response = await request("search", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query, top_k: 8 }),
    signal: AbortSignal.any([signal, AbortSignal.timeout(65_000)]),
  });
  return parseSearchResults(await response.json());
}
