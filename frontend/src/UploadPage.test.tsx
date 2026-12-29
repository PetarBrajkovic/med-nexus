import { cleanup, fireEvent, render, screen, within } from "@solidjs/testing-library";
import { flush } from "solid-js";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { UploadPage } from "./UploadPage";

const job = { job_id: 42, document_id: "95f1a3bf-8f20-47ff-9ad7-9568e25b6dc3" };
const jobPath = "/api/imports/42";
const summaryPath = `/api/documents/${job.document_id}/summary`;
const accepted = () => Response.json(job, { status: 202 });
const request = vi.fn<typeof fetch>();

function status(state: "queued" | "running" | "completed" | "interrupted", overrides = {}) {
  return Response.json({
    id: job.job_id, kind: "pdf", status: state, total: 1, skipped: 0,
    indexed: state === "completed" ? 1 : 0, failed: 0,
    started_at: "2026-07-01T12:00:00Z",
    finished_at: state === "queued" || state === "running" ? null : "2026-07-01T12:00:02Z",
    document_id: job.document_id, document_status: state === "completed" ? "indexed" : "pending",
    retryable: state === "interrupted", error: null, ...overrides,
  });
}

function summary() {
  return Response.json({
    document_id: job.document_id,
    document_summary: "Example document summary.",
    section_summaries: [
      { title: "Page 2", summary: "Example page summary." },
      { title: "Page 4", summary: "A literal <em>excerpt</em> in a summary." },
    ],
  });
}

function failure(status: number, code: string, message: string) {
  return Response.json({ error: { code, message } }, { status });
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  vi.stubGlobal("fetch", request.mockReset());
  render(() => <UploadPage />);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function tick(ms = 0) {
  await vi.advanceTimersByTimeAsync(ms);
  flush();
}

async function click(name: string) {
  fireEvent.click(screen.getByRole("button", { name }));
  await tick();
}

async function upload(file = new File(["%PDF-1.7"], "article.pdf", { type: "application/pdf" })) {
  const picker = screen.getByLabelText<HTMLInputElement>("PDF file");
  fireEvent.change(picker, { target: { files: [file] } });
  fireEvent.submit(picker.form!);
  await tick();
}

function paths() {
  return request.mock.calls.map(([path]) => path);
}

it.each(["application/pdf", ""])("posts one PDF with browser MIME '%s', follows queued/running, and reads ordered page fallback summaries", async type => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("queued"))
    .mockResolvedValueOnce(status("running")).mockResolvedValueOnce(status("running"))
    .mockResolvedValueOnce(status("completed")).mockResolvedValueOnce(summary());
  await upload(new File(["%PDF-1.7"], "article.PDF", { type }));
  expect(paths()).toEqual(["/api/documents/pdf", jobPath]);
  const init = request.mock.calls[0][1]!;
  expect(init.method).toBe("POST");
  expect(init.headers).toBeUndefined();
  expect(init.body).toBeInstanceOf(FormData);
  const parts = init.body as FormData;
  expect([...parts.keys()]).toEqual(["file"]);
  const part = parts.get("file") as File;
  expect(part.name).toBe("article.PDF");
  expect(part.type).toBe("application/pdf");
  const text = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsText(part);
  });
  expect(text).toBe("%PDF-1.7");

  expect(screen.getByRole("status").textContent).toBe("PDF job 42: queued.");
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Reset" }).disabled).toBe(true);
  await tick(2999);
  expect(request).toHaveBeenCalledTimes(2);
  await tick(1);
  expect(screen.getByRole("status").textContent).toBe("PDF job 42: running.");
  await tick(3000);
  expect(request).toHaveBeenCalledTimes(4);
  expect(screen.queryByRole("region", { name: "Generated summaries" })).toBeNull();
  await tick(3000);

  const results = screen.getByRole("region", { name: "Generated summaries" });
  expect(within(results).getByText(/not the original source text or evidence/)).toBeTruthy();
  expect(within(results).getByRole("heading", { name: "Document summary" })).toBeTruthy();
  expect(within(results).getByText("Example document summary.")).toBeTruthy();
  expect(within(results).getAllByRole("heading", { level: 4 }).map(heading => heading.textContent))
    .toEqual(["Page 2", "Page 4"]);
  expect(within(results).getByText("Example page summary.")).toBeTruthy();
  expect(within(results).getByText("A literal <em>excerpt</em> in a summary.").querySelector("em")).toBeNull();
  expect(screen.getByRole("status").textContent).toBe("PDF processing complete.");
  await tick(9000);
  expect(paths()).toEqual(["/api/documents/pdf", jobPath, jobPath, jobPath, jobPath, summaryPath]);
  await click("Reset");
  expect(screen.queryByRole("region", { name: "Generated summaries" })).toBeNull();
});

it("shows terminal extraction guidance without offering retry or looking up a summary", async () => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("completed", {
    indexed: 0, failed: 1, document_status: "failed", retryable: false,
    error: { code: "pdf_unreadable", message: "Upload a readable PDF with selectable text. OCR is not supported." },
  }));
  await upload();
  expect(screen.getByRole("alert").textContent).toBe("Upload a readable PDF with selectable text. OCR is not supported.");
  expect(screen.queryByRole("button", { name: "Retry PDF processing" })).toBeNull();
  await tick(9000);
  expect(paths()).toEqual(["/api/documents/pdf", jobPath]);
  await click("Reset");
  expect(screen.getByRole("button", { name: "Upload PDF" })).toBeTruthy();
});

it("stops on interruption and retries the saved PDF with a bodyless POST to the same job", async () => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("running"))
    .mockResolvedValueOnce(status("interrupted")).mockResolvedValueOnce(accepted())
    .mockResolvedValueOnce(status("queued")).mockResolvedValueOnce(status("completed"))
    .mockResolvedValueOnce(summary());
  await upload();
  expect(screen.queryByRole("button", { name: "Retry PDF processing" })).toBeNull();
  await tick(9000);
  expect(screen.getByRole("alert").textContent).toContain("PDF processing was interrupted.");
  expect(paths()).toEqual(["/api/documents/pdf", jobPath, jobPath]);
  const retry = screen.getByRole("button", { name: "Retry PDF processing" });
  fireEvent.click(retry);
  fireEvent.click(retry);
  await tick();
  const [path, init] = request.mock.calls[3];
  expect(path).toBe(`${jobPath}/retry`);
  expect(init?.method).toBe("POST");
  expect(init?.body).toBeUndefined();
  expect(screen.queryByRole("button", { name: "Retry PDF processing" })).toBeNull();
  await tick(9000);
  expect(paths().slice(4)).toEqual([jobPath, jobPath, summaryPath]);
  expect(screen.getByRole("region", { name: "Generated summaries" })).toBeTruthy();
});

it.each([false, true])("uses the server retryable flag (%s) for a terminal timeout", async retryable => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("completed", {
    indexed: 0, failed: 1, document_status: "failed", retryable,
    error: { code: "ai_timeout", message: "The AI service timed out while processing the PDF." },
  }));
  await upload();
  expect(screen.getByRole("alert").textContent).toContain("AI service timed out");
  expect(Boolean(screen.queryByRole("button", { name: "Retry PDF processing" }))).toBe(retryable);
  await tick(9000);
  expect(paths()).toEqual(["/api/documents/pdf", jobPath]);
});

it("checks status after a retry conflict without repeating the POST", async () => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("interrupted"))
    .mockResolvedValueOnce(failure(409, "job_running", "Job is already running."))
    .mockResolvedValueOnce(status("running")).mockResolvedValueOnce(status("completed"))
    .mockResolvedValueOnce(summary());
  await upload();
  await click("Retry PDF processing");
  expect(screen.getByRole("alert").textContent).toContain("already queued or running");
  expect(screen.queryByRole("button", { name: "Retry PDF processing" })).toBeNull();
  await click("Check status");
  await tick(3000);
  expect(paths()).toEqual(["/api/documents/pdf", jobPath, `${jobPath}/retry`, jobPath, jobPath, summaryPath]);
});

it("pauses on an HTTP timeout and resumes polling by GET, not by uploading or retrying", async () => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("running"))
    .mockResolvedValueOnce(failure(504, "ai_timeout", "The request timed out."))
    .mockResolvedValueOnce(status("running")).mockResolvedValueOnce(status("completed"))
    .mockResolvedValueOnce(summary());
  await upload();
  await tick(9000);
  expect(request).toHaveBeenCalledTimes(3);
  expect(screen.getByRole("alert").textContent).toContain("The status check timed out.");
  expect(screen.queryByRole("button", { name: "Retry PDF processing" })).toBeNull();
  await click("Check status");
  await tick(3000);
  expect(paths().slice(3)).toEqual([jobPath, jobPath, summaryPath]);
  expect(screen.getByText("Example page summary.")).toBeTruthy();
});

it("sets a deadline on a stalled status request and pauses after a browser timeout", async () => {
  const deadline = new AbortController();
  const timeout = vi.spyOn(AbortSignal, "timeout").mockReturnValue(deadline.signal);
  request.mockResolvedValueOnce(accepted()).mockImplementationOnce((_path, init) => new Promise((_, reject) => {
    const signal = init!.signal!;
    signal.addEventListener("abort", () => reject(signal.reason), { once: true });
  }));
  await upload();
  expect(timeout).toHaveBeenLastCalledWith(65_000);
  deadline.abort(new DOMException("Deadline elapsed", "TimeoutError"));
  await tick(9000);
  expect(paths()).toEqual(["/api/documents/pdf", jobPath]);
  expect(screen.getByRole("alert").textContent).toContain("The status check timed out.");
  expect(screen.getByRole("button", { name: "Check status" })).toBeTruthy();
});

it.each([
  [422, "bad_request", "choose a valid, unlocked PDF"],
  [413, "upload_too_large", "choose a PDF no larger than 20 MiB"],
  [504, "ai_timeout", "The PDF upload timed out"],
] as const)("shows upload guidance for HTTP %s without starting a poll", async (http, code, guidance) => {
  request.mockResolvedValueOnce(failure(http, code, "not rendered as upload guidance"));
  await upload();
  await tick(9000);
  expect(screen.getByRole("alert").textContent).toContain(guidance);
  expect(paths()).toEqual(["/api/documents/pdf"]);
  expect(screen.queryByRole("button", { name: "Retry PDF processing" })).toBeNull();
});

it("distinguishes unavailable summaries from processing failure", async () => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("completed"))
    .mockResolvedValueOnce(failure(404, "not_found", "No PDF summary is available."))
    .mockResolvedValueOnce(status("completed")).mockResolvedValueOnce(summary());
  await upload();
  await tick(9000);
  expect(screen.getByRole("alert").textContent).toContain("PDF processing completed. Generated summaries could not be loaded.");
  expect(paths()).toEqual(["/api/documents/pdf", jobPath, summaryPath]);
  expect(screen.queryByRole("button", { name: "Retry PDF processing" })).toBeNull();
  await click("Check status");
  expect(screen.getByRole("region", { name: "Generated summaries" })).toBeTruthy();
});

it("cancels the scheduled poll on unmount", async () => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("running"));
  await upload();
  cleanup();
  expect(vi.getTimerCount()).toBe(0);
  await tick(9000);
  expect(paths()).toEqual(["/api/documents/pdf", jobPath]);
});

it("aborts an in-flight status request on unmount and ignores even a late completion", async () => {
  let respond!: (response: Response) => void;
  request.mockResolvedValueOnce(accepted()).mockReturnValueOnce(new Promise(resolve => { respond = resolve; }));
  await upload();
  await tick(9000);
  expect(paths()).toEqual(["/api/documents/pdf", jobPath]);
  const signal = request.mock.calls[1][1]?.signal;
  expect(signal?.aborted).toBe(false);
  cleanup();
  expect(signal?.aborted).toBe(true);
  respond(status("completed"));
  await tick(9000);
  expect(paths()).toEqual(["/api/documents/pdf", jobPath]);
});
