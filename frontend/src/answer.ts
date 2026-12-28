export type AnswerChunk = {
  document_id: string;
  chunk_index: number;
  text: string;
  page: number | null;
  section: string | null;
  score: number;
};

export type AnswerCitation = {
  marker: number;
  document_id: string;
  chunk_index: number;
  title: string;
  pmid: string | null;
  url: string | null;
};

export type AnswerFinding = { text: string; citations: number[] };

export type AnswerResponse =
  | {
      abstained: false;
      answer: string;
      key_findings: AnswerFinding[];
      citations: AnswerCitation[];
      chunks: AnswerChunk[];
    }
  | {
      abstained: true;
      reason: "insufficient_evidence";
      answer: null;
      key_findings: [];
      citations: [];
      chunks: AnswerChunk[];
    };

export type AnswerPanelState =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "result"; response: AnswerResponse }
  | { kind: "error"; message: string };

const ANSWER_DEADLINE_MS = 195_000;

export class AnswerRequestError extends Error {}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function nullableText(value: unknown) {
  return value === null || typeof value === "string";
}

function hasChunkReference(value: Record<string, unknown>) {
  return typeof value.document_id === "string" && Number.isInteger(value.chunk_index);
}

function isChunk(value: unknown): value is AnswerChunk {
  return isRecord(value) && hasChunkReference(value)
    && typeof value.text === "string" && nullableText(value.section)
    && (value.page === null || Number.isInteger(value.page)) && Number.isFinite(value.score);
}

function isCitation(value: unknown): value is AnswerCitation {
  return isRecord(value) && hasChunkReference(value) && Number.isInteger(value.marker)
    && typeof value.title === "string" && nullableText(value.pmid) && nullableText(value.url);
}

function isFinding(value: unknown): value is AnswerFinding {
  return isRecord(value) && typeof value.text === "string"
    && Array.isArray(value.citations) && value.citations.every(Number.isInteger);
}

function isAnswer(value: unknown): value is AnswerResponse {
  if (!isRecord(value) || !Array.isArray(value.chunks) || !value.chunks.every(isChunk)
      || !Array.isArray(value.key_findings) || !Array.isArray(value.citations)) return false;
  if (value.abstained === true) {
    return value.reason === "insufficient_evidence" && value.answer === null
      && value.key_findings.length === 0 && value.citations.length === 0;
  }
  return value.abstained === false && typeof value.answer === "string" && !!value.answer.trim()
    && value.key_findings.every(isFinding) && value.citations.every(isCitation);
}

export async function requestAnswer(question: string, pageSignal: AbortSignal): Promise<AnswerResponse> {
  const deadline = AbortSignal.timeout(ANSWER_DEADLINE_MS);
  const signal = AbortSignal.any([pageSignal, deadline]);
  try {
    const response = await fetch("/api/answer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
      signal,
    });
    const body: unknown = await response.json();
    signal.throwIfAborted();
    if (!response.ok) {
      if (isRecord(body) && isRecord(body.error) && typeof body.error.code === "string"
          && typeof body.error.message === "string" && body.error.message.trim()) {
        throw new AnswerRequestError(body.error.message);
      }
      throw new Error("Invalid answer error response");
    }
    if (!isAnswer(body)) throw new Error("Invalid answer response");
    return body;
  } catch (error) {
    if (deadline.aborted) throw new AnswerRequestError("The answer request timed out. Try again.");
    throw error;
  }
}
