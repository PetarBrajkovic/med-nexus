import { createSignal, createUniqueId, onCleanup } from "solid-js";
import type { PdfUploadResult, UploadFormProps } from "./upload";
import "./upload-form.css";

const maxPdfBytes = 20 * 1024 * 1024;

type Selection = { file: File } | { message: string };
type FormState =
  | { kind: "idle" }
  | { kind: "invalid"; message: string }
  | { kind: "pending" }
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
  const retryJob = () => {
    const current = state();
    return current.kind === "failed" ? current.retryJob : undefined;
  };
  const feedback = () => {
    const current = state();
    return current.kind === "invalid" || current.kind === "failed" ? current.message : "";
  };

  function setState(next: FormState) {
    current = next;
    setView(next);
  }

  async function run(operation: (signal: AbortSignal) => Promise<PdfUploadResult>) {
    setState({ kind: "pending" });
    const { signal } = controller;
    try {
      const result = await operation(signal);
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
    void run(signal => props.onSubmit(selection.file, signal));
  }

  function retry() {
    if (controller.signal.aborted || current.kind !== "failed" || !current.retryJob) return;
    const job = current.retryJob;
    void run(signal => props.onRetry(job, signal));
  }

  return (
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
        Do not upload patient data. Choose one PDF with selectable text, up to 20 MiB.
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
          {retryJob() && <button type="button" onClick={retry}>Retry PDF processing</button>}
          <button type="reset" disabled={state().kind === "pending"}>Reset</button>
        </div>
        <p role="status">
          {state().kind === "pending" ? "Processing PDF…" :
            state().kind === "completed" ? "PDF processing complete." : ""}
        </p>
        {state().kind === "pending" && <progress aria-label="PDF processing" />}
      </div>
    </form>
  );
}
