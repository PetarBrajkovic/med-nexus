export type Evidence = {
  document_id: string;
  title: string;
  pmid: string | null;
  url: string | null;
  journal: string | null;
  year: number | null;
  text: string;
  section: string | null;
  score?: number | null;
};

export class SearchRequestError extends Error {
  constructor(readonly code: string, message: string) {
    super(message);
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function nullableText(value: unknown) {
  return value === null || typeof value === "string";
}

function isEvidence(value: unknown): value is Evidence {
  return isObject(value)
    && typeof value.document_id === "string"
    && typeof value.title === "string"
    && typeof value.text === "string"
    && nullableText(value.pmid)
    && nullableText(value.url)
    && nullableText(value.journal)
    && (value.year === null || Number.isInteger(value.year))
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
    if (isObject(body) && isObject(body.error) && typeof body.error.code === "string"
        && typeof body.error.message === "string" && body.error.message.trim()) {
      throw new SearchRequestError(body.error.code, body.error.message);
    }
    throw new Error("Invalid search error response");
  }
  if (!isObject(body) || !Array.isArray(body.results) || !body.results.every(isEvidence)) {
    throw new Error("Invalid search results");
  }
  return body.results;
}
