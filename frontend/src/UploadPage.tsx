import { UploadForm } from "./UploadForm";
import { readPdfJob, readPdfSummary, retryPdf, uploadPdf, type UploadFormProps } from "./upload";
import { ApiRequestError } from "./api";
import { useSessionApi } from "./session-api";

function waitForNextPoll(signal: AbortSignal) {
  signal.throwIfAborted();
  return new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", stop);
      resolve();
    }, 3000);
    function stop() {
      clearTimeout(timer);
      reject(signal.reason);
    }
    signal.addEventListener("abort", stop, { once: true });
  });
}

function timedOut(error: unknown) {
  return (error instanceof ApiRequestError && error.status === 504) ||
    (error instanceof DOMException && error.name === "TimeoutError");
}

export function UploadPage() {
  const api = useSessionApi();

  const followJob: UploadFormProps["onCheck"] = async (job, signal, report) => {
    let current;
    try {
      while (true) {
        current = await readPdfJob(api, job, signal);
        signal.throwIfAborted();
        if (current.status !== "queued" && current.status !== "running") break;
        report(`PDF job ${job.job_id}: ${current.status}.`);
        await waitForNextPoll(signal);
      }
    } catch (error) {
      signal.throwIfAborted();
      if (error instanceof ApiRequestError && error.status === 403) return { kind: "failed", message: error.message };
      if (error instanceof ApiRequestError && error.status === 404) {
        return { kind: "failed", message: `PDF job ${job.job_id} was not found. Check the shared library before uploading again.` };
      }
      const reason = timedOut(error) ? "The status check timed out." : "Could not read the job status.";
      return { kind: "failed", message: `${reason} Check PDF job ${job.job_id} without uploading again.`, checkJob: job };
    }

    if (current.status === "interrupted") {
      const guidance = current.error?.message ?? (current.retryable
        ? "Retry processing the saved PDF."
        : "Reset and upload a replacement PDF.");
      return {
        kind: "failed", message: `PDF processing was interrupted. ${guidance}`,
        retryJob: current.retryable ? job : undefined,
      };
    }
    if (current.failed !== 0 || current.indexed !== 1 || current.document_status !== "indexed" || current.error) {
      return {
        kind: "failed",
        message: current.error?.message ?? (current.retryable
          ? "PDF processing failed. Retry processing the saved PDF."
          : "PDF processing failed. Reset and choose a readable PDF with selectable text."),
        retryJob: current.retryable ? job : undefined,
      };
    }

    report("PDF processing complete. Loading generated summaries…");
    try {
      const summary = await readPdfSummary(api, job, signal);
      return { kind: "completed", summary };
    } catch (error) {
      signal.throwIfAborted();
      if (error instanceof ApiRequestError && error.status === 403) return { kind: "failed", message: error.message };
      const reason = timedOut(error) ? "The summary request timed out." : "Generated summaries could not be loaded.";
      return { kind: "failed", message: `PDF processing completed. ${reason} Check status to load them again.`, checkJob: job };
    }
  };

  const submit: UploadFormProps["onSubmit"] = async (file, signal, report) => {
    let job;
    try {
      job = await uploadPdf(api, file, signal);
    } catch (error) {
      signal.throwIfAborted();
      if (error instanceof ApiRequestError && error.status === 403) return { kind: "failed", message: error.message };
      if (error instanceof ApiRequestError && error.status === 413) {
        return { kind: "failed", message: "The server rejected the size. Reset and choose a PDF no larger than 20 MiB." };
      }
      if (error instanceof ApiRequestError && error.status === 422) {
        return { kind: "failed", message: "The server rejected this PDF. Reset and choose a valid, unlocked PDF with selectable text." };
      }
      const reason = timedOut(error) ? "The PDF upload timed out." : "Could not confirm the PDF upload.";
      return { kind: "failed", message: `${reason} Check the shared library before uploading again.` };
    }
    return followJob(job, signal, report);
  };

  const retry: UploadFormProps["onRetry"] = async (job, signal, report) => {
    let accepted;
    try {
      accepted = await retryPdf(api, job, signal);
    } catch (error) {
      signal.throwIfAborted();
      if (error instanceof ApiRequestError && error.status === 403) return { kind: "failed", message: error.message };
      if (error instanceof ApiRequestError && error.status === 404) {
        return { kind: "failed", message: `PDF job ${job.job_id} was not found. Check the shared library before uploading again.` };
      }
      const reason = error instanceof ApiRequestError && error.code === "job_running"
        ? "This job is already queued or running."
        : error instanceof ApiRequestError && error.code === "job_not_retryable"
          ? "This job is no longer eligible for retry."
          : timedOut(error) ? "The retry request timed out." : "Could not confirm the retry.";
      return { kind: "failed", message: `${reason} Check status before trying again.`, checkJob: job };
    }
    return followJob(accepted, signal, report);
  };

  return (
    <main>
      <h1>PDF upload</h1>
      <UploadForm onSubmit={submit} onRetry={retry} onCheck={followJob} />
    </main>
  );
}
