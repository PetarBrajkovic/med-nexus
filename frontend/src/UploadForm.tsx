import { createSignal, createUniqueId, For, onCleanup, Show } from "solid-js";
import type { PdfUploadOperation, PdfUploadResult, UploadFormProps } from "./upload";
import "./upload-form.css";

const maxPdfBytes = 20 * 1024 * 1024;

type Selection = { file: File } | { message: string };
type FormState =
  | { kind: "idle" }
  | { kind: "invalid"; message: string }
  | { kind: "pending"; message: string }
  | PdfUploadResult;

function selectPdf(files: FileList | null): Selection {
  if (files?.length !== 1) return { message: "Choose one PDF file." };
  const file = files[0];
  const isPdf = file.type ? file.type === "application/pdf" : /\.pdf$/i.test(file.name);
  if (!isPdf) return { message: "Choose a PDF file." };
  if (file.size === 0) return { message: "Choose a PDF that is not empty." };
  if (file.size > maxPdfBytes) return { message: "Choose a PDF no larger than 20 MiB." };
  return { file };
}

export function UploadForm(props: UploadFormProps) {
  let current: FormState = { kind: "idle" };
  const [state, setView] = createSignal<FormState>(current);
  const controller = new AbortController();
  onCleanup(() => controller.abort());

  const id = createUniqueId();
  const guidanceId = `${id}-guidance`;
  const errorId = `${id}-error`;
  let picker!: HTMLInputElement;

  const isSelecting = (current: FormState) => current.kind === "idle" || current.kind === "invalid";
  const failure = () => {
    const current = state();
    return current.kind === "failed" ? current : undefined;
  };
  const summary = () => {
    const current = state();
    return current.kind === "completed" ? current.summary : undefined;
  };
  const status = () => {
    const current = state();
    if (current.kind === "pending") return current.message;
    return current.kind === "completed" ? "PDF processing complete." : "";
  };
  const feedback = () => {
    const current = state();
    return current.kind === "invalid" || current.kind === "failed" ? current.message : "";
  };

  function setState(next: FormState) {
    current = next;
    setView(next);
  }

  async function run<Input>(operation: PdfUploadOperation<Input>, input: Input) {
    setState({ kind: "pending", message: "Processing PDF…" });
    const { signal } = controller;
    try {
      const result = await operation(input, signal, message => {
        if (!signal.aborted && current.kind === "pending" && current.message !== message) {
          setState({ kind: "pending", message });
        }
      });
      if (!signal.aborted) setState(result);
    } catch {
      if (!signal.aborted) {
        setState({ kind: "failed", message: "Could not confirm PDF processing. Check the shared library before uploading again." });
      }
    }
  }

  function submit() {
    if (controller.signal.aborted || !isSelecting(current)) return;
    const selection = selectPdf(picker.files);
    if ("message" in selection) {
      setState({ kind: "invalid", message: selection.message });
      picker.focus();
      return;
    }
    void run(props.onSubmit, selection.file);
  }

  function continueJob(action: "retryJob" | "checkJob") {
    if (controller.signal.aborted || current.kind !== "failed") return;
    const job = current[action];
    if (job) void run(action === "retryJob" ? props.onRetry : props.onCheck, job);
  }

  return (
    <>
      <form class="upload-form" onSubmit={event => {
        event.preventDefault();
        submit();
      }} onReset={event => {
        event.preventDefault();
        if (current.kind === "pending") return;
        picker.value = "";
        setState({ kind: "idle" });
      }}>
        <p id={guidanceId}>
          Uploaded PDFs go into the shared library and are visible to all MedNexus users.
          Upload public literature only. Do not upload patient data. Choose one PDF with selectable text, up to 20 MiB.
          Image-only scans are not supported.
        </p>
        <div>
          <label>
            PDF file
            <input ref={picker} name="file" type="file" accept="application/pdf,.pdf"
              disabled={!isSelecting(state())}
              aria-invalid={state().kind === "invalid" ? "true" : undefined}
              aria-describedby={state().kind === "invalid" ? `${guidanceId} ${errorId}` : guidanceId}
              onChange={event => {
                if (!isSelecting(current)) return;
                const files = event.currentTarget.files;
                if (!files?.length) {
                  setState({ kind: "idle" });
                  return;
                }
                const selection = selectPdf(files);
                setState("message" in selection
                  ? { kind: "invalid", message: selection.message }
                  : { kind: "idle" });
              }} />
          </label>
          <p id={errorId} role="alert" class="error">{feedback()}</p>
        </div>
        <div>
          <div class="upload-form-actions">
            {isSelecting(state()) && <button type="submit">Upload PDF</button>}
            {failure()?.retryJob && <button type="button" onClick={() => continueJob("retryJob")}>Retry PDF processing</button>}
            {failure()?.checkJob && <button type="button" onClick={() => continueJob("checkJob")}>Check status</button>}
            <button type="reset" disabled={state().kind === "pending"}>Reset</button>
          </div>
          <p role="status">{status()}</p>
          {state().kind === "pending" && <progress aria-label="PDF processing" />}
        </div>
      </form>
      <Show when={summary()}>{value => (
        <section class="pdf-summaries" aria-label="Generated summaries">
          <h2>Generated summaries</h2>
          <p>These AI-generated summaries are not the original source text or evidence.</p>
          <h3>Document summary</h3>
          <p class="summary-text">{value().document_summary}</p>
          <h3>Section and page summaries</h3>
          <For each={value().section_summaries}>{section => (
            <div>
              <h4>{section.title}</h4>
              <p class="summary-text">{section.summary}</p>
            </div>
          )}</For>
        </section>
      )}</Show>
    </>
  );
}
