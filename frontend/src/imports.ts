import { requestApi } from "./api";

export type ImportRequest =
  | { query: string; max_results: number }
  | { pmids: string[]; similar_per_pmid?: number };

export type Job = {
  id: number;
  status: "running" | "completed" | "interrupted";
  total: number;
  indexed: number;
  failed: number;
  skipped: number;
};

async function request(api: typeof requestApi, path: string, signal: AbortSignal, options: RequestInit = {}) {
  const response = await api(`imports/${path}`, {
    ...options,
    signal: AbortSignal.any([signal, AbortSignal.timeout(30_000)]),
  });
  return response.json();
}

export async function submitImport(api: typeof requestApi, input: ImportRequest | number, signal: AbortSignal): Promise<number> {
  const accepted = typeof input === "number"
    ? await request(api, `${input}/retry`, signal, { method: "POST" })
    : await request(api, "pubmed", signal, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(input),
      });
  if (!Number.isSafeInteger(accepted?.job_id) || accepted.job_id < 1) {
    throw new Error("Invalid ingest job ID");
  }
  return accepted.job_id;
}

export async function readJob(api: typeof requestApi, id: number, signal: AbortSignal): Promise<Job> {
  const job = await request(api, String(id), signal);
  if (job?.id !== id || !["running", "completed", "interrupted"].includes(job.status) ||
      ![job.total, job.indexed, job.failed, job.skipped].every(n => Number.isSafeInteger(n) && n >= 0)) {
    throw new Error("Invalid ingest job status");
  }
  return job;
}
