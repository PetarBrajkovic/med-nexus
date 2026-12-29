import { createSignal, For, onCleanup } from "solid-js";
import { searchEvidence, type Evidence } from "./search";
import { ApiRequestError } from "./api";
import { useSessionApi } from "./session-api";

type SearchState =
  | { kind: "idle" | "loading" }
  | { kind: "results"; query: string; evidence: Evidence[] }
  | { kind: "error"; message: string };

function EvidenceItem(props: { evidence: Evidence }) {
  const { title, pmid, url, journal, year, section, page, score, text } = props.evidence;
  const publication = [journal, year].filter(value => value !== null && value !== "").join(" · ");
  const pubmedUrl = pmid && /^\d+$/.test(pmid) && url === `https://pubmed.ncbi.nlm.nih.gov/${pmid}/`
    ? url
    : null;

  return (
    <li>
      <h3>{title}</h3>
      {pmid && <p>{pubmedUrl ? <a href={pubmedUrl}>PMID {pmid}</a> : <>PMID {pmid}</>}</p>}
      {publication && <p>{publication}</p>}
      {section && <p>Section: {section}</p>}
      {page != null && <p>Page {page}</p>}
      {score != null && <p>Score: {score}</p>}
      <blockquote>{text}</blockquote>
    </li>
  );
}

function statusMessage(state: SearchState) {
  if (state.kind === "loading") return "Searching for evidence…";
  if (state.kind === "results") {
    const count = state.evidence.length;
    if (!count) return "No matching evidence was found in the knowledge base.";
    return `${count} evidence ${count === 1 ? "passage" : "passages"} found.`;
  }
  return "";
}

export function SearchPage() {
  const request = useSessionApi();
  const [state, setState] = createSignal<SearchState>({ kind: "idle" });
  const controller = new AbortController();
  onCleanup(() => controller.abort());

  async function submit(form: HTMLFormElement) {
    if (state().kind === "loading") return;
    const query = String(new FormData(form).get("query")).trim();
    if (!query) {
      setState({ kind: "error", message: "Enter a question to search for evidence." });
      return;
    }

    setState({ kind: "loading" });
    try {
      const evidence = await searchEvidence(request, query, controller.signal);
      if (!controller.signal.aborted) setState({ kind: "results", query, evidence });
    } catch (error) {
      if (controller.signal.aborted) return;
      const message = error instanceof ApiRequestError && (error.code || error.status === 403)
        ? error.message
        : "Could not complete the search. Check the connection and try again.";
      setState({ kind: "error", message });
    }
  }

  const results = () => {
    const current = state();
    return current.kind === "results" ? current : undefined;
  };
  const evidence = () => results()?.evidence ?? [];
  const errorMessage = () => {
    const current = state();
    return current.kind === "error" ? current.message : "";
  };

  return (
    <main>
      <h1>Evidence search</h1>
      <p id="search-guidance">Search supports clinical judgment, not diagnosis. Do not enter patient information.</p>
      <form onSubmit={event => {
        event.preventDefault();
        void submit(event.currentTarget);
      }}>
        <label>
          Question
          <input name="query" type="search" required aria-describedby="search-guidance" />
        </label>
        <button disabled={state().kind === "loading"}>Search</button>
      </form>
      {results() && <p id="submitted-question">Results for: {results()?.query}</p>}
      <div role="status" aria-describedby={results() ? "submitted-question" : undefined}>
        {statusMessage(state())}
      </div>
      <div role="alert">
        {errorMessage() && <p class="error">{errorMessage()}</p>}
      </div>
      {evidence().length > 0 && (
        <section aria-labelledby="evidence-heading" aria-describedby="submitted-question">
          <h2 id="evidence-heading">Retrieved evidence</h2>
          <ol class="evidence-list">
            <For each={evidence()}>{item => <EvidenceItem evidence={item} />}</For>
          </ol>
        </section>
      )}
    </main>
  );
}
