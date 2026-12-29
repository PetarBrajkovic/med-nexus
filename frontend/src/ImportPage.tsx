import { createSignal, onCleanup, Show } from "solid-js";
import { readJob, submitImport, type ImportRequest, type Job } from "./imports";
import { ApiRequestError } from "./api";
import { useSessionApi } from "./session-api";

function summary(job: Job) {
  if (job.status !== "completed" || !job.failed) return job.status;
  return `completed with ${job.failed} ${job.failed === 1 ? "failure" : "failures"}`;
}

function Progress(props: { job: Job }) {
  return (
    <section aria-live="polite" aria-label="Ingest job">
      <h2>Job {props.job.id}: {summary(props.job)}</h2>
      <dl>
        <div><dt>Total</dt><dd>{props.job.total}</dd></div>
        <div><dt>Indexed</dt><dd>{props.job.indexed}</dd></div>
        <div><dt>Failed</dt><dd>{props.job.failed}</dd></div>
        <div><dt>Skipped</dt><dd>{props.job.skipped}</dd></div>
      </dl>
    </section>
  );
}

export function ImportPage() {
  const api = useSessionApi();
  const [byId, setById] = createSignal(false);
  const [busy, setBusyView] = createSignal(false);
  const [job, setJob] = createSignal<Job>();
  const [error, setError] = createSignal("");
  const [resumeId, setResumeId] = createSignal<number>();
  const controller = new AbortController();
  const { signal } = controller;
  let timer: ReturnType<typeof setTimeout>;
  let working = false;

  onCleanup(() => {
    controller.abort();
    clearTimeout(timer);
  });

  function begin() {
    working = true;
    setBusyView(true);
    setResumeId(undefined);
    setError("");
  }

  function finish() {
    working = false;
    setBusyView(false);
  }

  async function poll(id: number) {
    try {
      const current = await readJob(api, id, signal);
      if (signal.aborted) return;
      setJob(current);
      if (current.status === "running") {
        timer = setTimeout(() => void poll(id), 3000);
        return;
      }
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof ApiRequestError && error.status === 403) {
        setJob(undefined);
        setError(error.message);
      } else {
        setError(`Could not refresh job ${id}. Its current status is unknown.`);
        setResumeId(id);
      }
    }
    finish();
  }

  async function start(input: ImportRequest | number) {
    begin();
    if (typeof input !== "number") setJob(undefined);
    try {
      const id = await submitImport(api, input, signal);
      if (signal.aborted) return;
      setJob(undefined);
      void poll(id);
    } catch (err) {
      if (signal.aborted) return;
      finish();
      if (err instanceof ApiRequestError && err.status === 403) {
        setJob(undefined);
        setError(err.message);
      } else if (typeof input === "number") {
        setError("Could not confirm retry. Check the job status before retrying.");
        setResumeId(input);
      } else if ("similar_per_pmid" in input && err instanceof ApiRequestError && err.status === 422) {
        setError("The server rejected this request. Set similar articles to 0 to import only the listed PMIDs.");
      } else {
        setError("Could not confirm the import. Check the request and connection.");
      }
    }
  }

  function interruptedJob() {
    const current = job();
    if (current?.status === "interrupted" && !resumeId()) return current;
  }

  function retry() {
    const current = interruptedJob();
    if (working || !current || current.total === 0) return;
    void start(current.id);
  }

  function submit(form: HTMLFormElement) {
    if (working) return;
    const fields = new FormData(form);
    if (byId()) {
      const pmids = String(fields.get("pmids")).split(/[\s,]+/).filter(Boolean);
      if (!pmids.length || pmids.some(id => !/^\d+$/.test(id))) {
        setError("Enter numeric PMIDs separated by commas or whitespace.");
        return;
      }
      const similar = Number(fields.get("similar"));
      void start(similar ? { pmids, similar_per_pmid: similar } : { pmids });
    } else {
      const query = String(fields.get("query")).trim();
      if (!query) {
        setError("Enter a PubMed query.");
        return;
      }
      void start({ query, max_results: Number(fields.get("limit")) });
    }
  }

  return (
    <main>
      <h1>PubMed import</h1>
      <form onSubmit={event => {
        event.preventDefault();
        submit(event.currentTarget);
      }}>
        <label>Import by
          <select onChange={event => setById(event.currentTarget.value === "pmids")}>
            <option value="query">Search query</option>
            <option value="pmids">PMID list</option>
          </select>
        </label>
        {byId() ? (
          <>
            <label>PMIDs (comma or whitespace separated)
              <textarea name="pmids" required rows={3} />
            </label>
            <label>Similar articles per PMID
              <input name="similar" type="number" min="0" max="4294967295" value="0" required />
            </label>
          </>
        ) : (
          <>
            <label>PubMed query<input name="query" required /></label>
            <label>Maximum results
              <input name="limit" type="number" min="1" max="4294967295" value="100" required />
            </label>
          </>
        )}
        <button disabled={busy()}>Start import</button>
      </form>
      {busy() && !job() && <p role="status">Waiting for job status…</p>}
      <Show when={job()}>{current => <Progress job={current()} />}</Show>
      {error() && <p role="alert" class="error">{error()}</p>}
      <Show when={resumeId()}>{id => (
        <button onClick={() => {
          if (working) return;
          const jobId = id();
          begin();
          void poll(jobId);
        }}>Check status</button>
      )}</Show>
      <Show when={interruptedJob()}>{current => (
        <Show when={current().total > 0} fallback={<p>No PMID list was saved. Start a new import.</p>}>
          <button disabled={busy()} onClick={retry}>Retry</button>
        </Show>
      )}</Show>
    </main>
  );
}
