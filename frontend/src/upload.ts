import { apiError, isRecord } from "./api";

export type PdfUploadJob = { job_id: number; document_id: string };

type SectionSummary = { title: string; summary: string };
export type PdfSummary = {
  document_id: string;
  document_summary: string;
  section_summaries: SectionSummary[];
};

export type PdfUploadResult =
  | { kind: "completed"; summary: PdfSummary }
  | { kind: "failed"; message: string; retryJob?: PdfUploadJob; checkJob?: PdfUploadJob };

export type PdfUploadOperation<Input> = (
  input: Input,
  signal: AbortSignal,
  report: (message: string) => void,
) => Promise<PdfUploadResult>;

export type UploadFormProps = {
  onSubmit: PdfUploadOperation<File>;
  onRetry: PdfUploadOperation<PdfUploadJob>;
  onCheck: PdfUploadOperation<PdfUploadJob>;
};

export class PdfRequestError extends Error {
  constructor(readonly status: number, readonly code?: string) {
    super(`HTTP ${status}`);
  }
}

async function request(path: string, pageSignal: AbortSignal, init?: RequestInit): Promise<unknown> {
  pageSignal.throwIfAborted();
  const signal = AbortSignal.any([pageSignal, AbortSignal.timeout(65_000)]);
  const response = await fetch(`/api/${path}`, { ...init, cache: "no-store", signal });
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => undefined);
    signal.throwIfAborted();
    throw new PdfRequestError(response.status, apiError(body)?.code);
  }
  const body: unknown = await response.json();
  signal.throwIfAborted();
  return body;
}

function acceptedJob(body: unknown): PdfUploadJob {
  if (!isRecord(body) || typeof body.job_id !== "number" ||
      !Number.isSafeInteger(body.job_id) || body.job_id < 1 ||
      typeof body.document_id !== "string" || !body.document_id.trim()) {
    throw new Error("Invalid PDF job receipt");
  }
  return { job_id: body.job_id, document_id: body.document_id };
}

export async function uploadPdf(file: File, signal: AbortSignal) {
  const body = new FormData();
  body.append("file", file.type ? file : file.slice(0, file.size, "application/pdf"), file.name);
  return acceptedJob(await request("documents/pdf", signal, { method: "POST", body }));
}

export async function retryPdf(job: PdfUploadJob, signal: AbortSignal) {
  const accepted = acceptedJob(await request(`imports/${job.job_id}/retry`, signal, { method: "POST" }));
  if (accepted.job_id !== job.job_id || accepted.document_id !== job.document_id) {
    throw new Error("Retry returned a different PDF job");
  }
  return accepted;
}

export async function readPdfJob(job: PdfUploadJob, signal: AbortSignal) {
  const body = await request(`imports/${job.job_id}`, signal);
  if (!isRecord(body) || body.id !== job.job_id || body.kind !== "pdf" ||
      body.document_id !== job.document_id) throw new Error("Invalid PDF job identity");

  const { status, document_status, indexed, failed, retryable } = body;
  const error = apiError(body);
  if ((status !== "queued" && status !== "running" && status !== "completed" && status !== "interrupted") ||
      (document_status !== "pending" && document_status !== "indexed" && document_status !== "failed") ||
      (indexed !== 0 && indexed !== 1) || (failed !== 0 && failed !== 1) ||
      typeof retryable !== "boolean" || (body.error !== null && !error)) {
    throw new Error("Invalid PDF job status");
  }
  return { status, document_status, indexed, failed, retryable, error };
}

function isSectionSummary(value: unknown): value is SectionSummary {
  return isRecord(value) && typeof value.title === "string" && typeof value.summary === "string";
}

export async function readPdfSummary(job: PdfUploadJob, signal: AbortSignal): Promise<PdfSummary> {
  const body = await request(`documents/${encodeURIComponent(job.document_id)}/summary`, signal);
  if (!isRecord(body) || body.document_id !== job.document_id || typeof body.document_summary !== "string" ||
      !Array.isArray(body.section_summaries) || !body.section_summaries.every(isSectionSummary)) {
    throw new Error("Invalid PDF summary");
  }
  return { document_id: job.document_id, document_summary: body.document_summary, section_summaries: body.section_summaries };
}
