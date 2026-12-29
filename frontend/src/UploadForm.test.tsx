import { cleanup, fireEvent, render, screen } from "@solidjs/testing-library";
import { flush } from "solid-js";
import { afterEach, expect, it, vi } from "vitest";
import { UploadForm } from "./UploadForm";
import type { PdfUploadResult, UploadFormProps } from "./upload";

const job = { job_id: 42, document_id: "95f1a3bf-8f20-47ff-9ad7-9568e25b6dc3" };

const completed = {
  kind: "completed",
  summary: { document_id: job.document_id, document_summary: "Overview", section_summaries: [] },
} satisfies PdfUploadResult;

function pdf() {
  return new File(["example"], "example.pdf", { type: "application/pdf" });
}

function pendingResult() {
  let finish!: (result: PdfUploadResult) => void;
  const promise = new Promise<PdfUploadResult>(resolve => { finish = resolve; });
  return { promise, finish };
}

function setup() {
  const onSubmit = vi.fn<UploadFormProps["onSubmit"]>();
  const onRetry = vi.fn<UploadFormProps["onRetry"]>();
  const onCheck = vi.fn<UploadFormProps["onCheck"]>();
  const { unmount } = render(() => <UploadForm onSubmit={onSubmit} onRetry={onRetry} onCheck={onCheck} />);
  const picker = screen.getByLabelText<HTMLInputElement>("PDF file");
  const form = picker.form!;
  return { picker, form, onSubmit, onRetry, unmount };
}

function choose(picker: HTMLInputElement, ...files: File[]) {
  fireEvent.change(picker, { target: { files } });
  flush();
}

async function settle() {
  await Promise.resolve();
  flush();
}

afterEach(cleanup);

it("explains shared visibility, the patient-data ban and no OCR before selection", () => {
  const { picker } = setup();
  const guidance = document.getElementById(picker.getAttribute("aria-describedby")!)!.textContent;
  expect(guidance).toContain("visible to all MedNexus users");
  expect(guidance).toContain("Upload public literature only.");
  expect(guidance).toContain("Do not upload patient data");
  expect(guidance).toContain("Image-only scans are not supported");
  expect(picker.name).toBe("file");
  expect(picker.multiple).toBe(false);
});

it("reports a missing file and focuses the input on submit", () => {
  const { picker, form, onSubmit } = setup();
  fireEvent.submit(form);
  flush();
  expect(screen.getByRole("alert").textContent).toBe("Choose one PDF file.");
  expect(document.activeElement).toBe(picker);
  expect(onSubmit).not.toHaveBeenCalled();
});

it.each([
  ["multiple files", () => [pdf(), pdf()], "Choose one PDF file."],
  ["a known different MIME with a PDF name", () => [new File(["text"], "note.pdf", { type: "text/plain" })], "Choose a PDF file."],
  ["no MIME or PDF suffix", () => [new File(["text"], "note.txt")], "Choose a PDF file."],
  ["an empty PDF", () => [new File([], "empty.pdf", { type: "application/pdf" })], "Choose a PDF that is not empty."],
  ["over 20 MiB", () => [new File([new Uint8Array(20_971_521)], "large.pdf", { type: "application/pdf" })], "Choose a PDF no larger than 20 MiB."],
] as const)("rejects %s on selection and submission", (_name, files, message) => {
  const { picker, form, onSubmit } = setup();
  choose(picker, ...files());
  const alert = screen.getByRole("alert");
  expect(alert.textContent).toBe(message);
  expect(picker.getAttribute("aria-invalid")).toBe("true");
  expect(picker.getAttribute("aria-describedby")?.split(" ")).toContain(alert.id);
  fireEvent.submit(form);
  flush();
  expect(onSubmit).not.toHaveBeenCalled();
});

it("accepts 20 MiB and a case-insensitive PDF suffix when MIME is missing", async () => {
  const { picker, form, onSubmit } = setup();
  const file = new File([new Uint8Array(20_971_520)], "example.PDF");
  onSubmit.mockResolvedValue(completed);
  choose(picker, file);
  fireEvent.submit(form);
  await settle();
  expect(onSubmit).toHaveBeenCalledExactlyOnceWith(file, expect.any(AbortSignal), expect.any(Function));
  expect(screen.getByRole("status").textContent).toBe("PDF processing complete.");
});

it("submits once, shows indeterminate progress, and requires reset before another upload", async () => {
  const { picker, form, onSubmit, onRetry } = setup();
  const result = pendingResult();
  onSubmit.mockReturnValue(result.promise);
  const file = pdf();
  choose(picker, file);
  fireEvent.submit(form);
  fireEvent.submit(form);
  fireEvent.reset(form);
  flush();
  expect(onSubmit).toHaveBeenCalledExactlyOnceWith(file, expect.any(AbortSignal), expect.any(Function));
  expect(screen.getByRole("status").textContent).toBe("Processing PDF…");
  expect(screen.getByRole("progressbar", { name: "PDF processing" }).hasAttribute("value")).toBe(false);
  expect(picker.disabled).toBe(true);
  expect(picker.files?.[0]).toBe(file);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Reset" }).disabled).toBe(true);
  result.finish(completed);
  await settle();
  expect(screen.getByRole("status").textContent).toBe("PDF processing complete.");
  expect(screen.queryByRole("progressbar")).toBeNull();
  fireEvent.submit(form);
  expect(onSubmit).toHaveBeenCalledTimes(1);
  expect(onRetry).not.toHaveBeenCalled();
  const resetPicker = vi.spyOn(picker, "value", "set");
  fireEvent.reset(form);
  flush();
  expect(picker.disabled).toBe(false);
  expect(resetPicker).toHaveBeenCalledExactlyOnceWith("");
  expect(screen.getByRole("status").textContent).toBe("");
  expect(screen.getByRole("button", { name: "Upload PDF" })).toBeTruthy();
});

it("retries an eligible failure by job identity without submitting the file again", async () => {
  const { picker, form, onSubmit, onRetry } = setup();
  const result = pendingResult();
  onSubmit.mockResolvedValue({ kind: "failed", message: "Processing was interrupted.", retryJob: job });
  onRetry.mockReturnValue(result.promise);
  choose(picker, pdf());
  fireEvent.submit(form);
  await settle();
  expect(screen.getByRole("alert").textContent).toBe("Processing was interrupted.");
  const retry = screen.getByRole("button", { name: "Retry PDF processing" });
  fireEvent.click(retry);
  fireEvent.click(retry);
  fireEvent.submit(form);
  flush();
  expect(onRetry).toHaveBeenCalledExactlyOnceWith(job, expect.any(AbortSignal), expect.any(Function));
  expect(onSubmit).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("status").textContent).toBe("Processing PDF…");
  expect(screen.getByRole("alert").textContent).toBe("");
  result.finish(completed);
  await settle();
  expect(screen.getByRole("status").textContent).toBe("PDF processing complete.");
});

it("shows an unexpected failure without exposing exception text or offering an unsafe retry", async () => {
  const { picker, form, onSubmit } = setup();
  onSubmit.mockRejectedValue(new Error("internal details"));
  choose(picker, pdf());
  fireEvent.submit(form);
  await settle();
  expect(screen.getByRole("alert").textContent).toContain("Could not confirm");
  expect(screen.getByRole("alert").textContent).not.toContain("internal details");
  expect(screen.queryByRole("button", { name: "Retry PDF processing" })).toBeNull();
  fireEvent.reset(form);
  flush();
  expect(screen.getByRole("alert").textContent).toBe("");
});

it("shows a non-retryable PDF rejection and lets the user start over", async () => {
  const { picker, form, onSubmit } = setup();
  onSubmit.mockResolvedValue({ kind: "failed", message: "This PDF has no extractable text." });
  choose(picker, pdf());
  fireEvent.submit(form);
  await settle();
  expect(screen.getByRole("alert").textContent).toBe("This PDF has no extractable text.");
  expect(screen.queryByRole("button", { name: "Retry PDF processing" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Reset" }));
  flush();
  expect(picker.disabled).toBe(false);
  expect(screen.getByRole("alert").textContent).toBe("");
});

it("clears validation on reset and accepts a replacement file after an invalid selection", async () => {
  const { picker, form, onSubmit } = setup();
  onSubmit.mockResolvedValue(completed);
  choose(picker, new File([], "empty.pdf"));
  fireEvent.reset(form);
  flush();
  expect(screen.getByRole("alert").textContent).toBe("");
  expect(picker.hasAttribute("aria-invalid")).toBe(false);
  choose(picker, new File([], "empty.pdf"));
  const file = pdf();
  choose(picker, file);
  expect(screen.getByRole("alert").textContent).toBe("");
  fireEvent.submit(form);
  await settle();
  expect(onSubmit).toHaveBeenCalledExactlyOnceWith(file, expect.any(AbortSignal), expect.any(Function));
});

it("aborts the callback signal on unmount", async () => {
  const { picker, form, onSubmit, unmount } = setup();
  const result = pendingResult();
  onSubmit.mockReturnValue(result.promise);
  choose(picker, pdf());
  fireEvent.submit(form);
  const signal = onSubmit.mock.calls[0][1];
  expect(signal.aborted).toBe(false);
  unmount();
  expect(signal.aborted).toBe(true);
  result.finish(completed);
  await settle();
});
