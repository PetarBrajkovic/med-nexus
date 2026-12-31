import { useParams } from "@solidjs/router";
import { createSignal, For, onCleanup, Show } from "solid-js";
import { AnswerPanel } from "./AnswerPanel";
import { ApiRequestError, deniedMessage } from "./api";
import { EvidenceList } from "./EvidenceList";
import {
  deleteHistoryEntry, readHistory, readHistoryDetail, type HistoryDetail, type HistoryItem, type HistoryList,
} from "./history";
import { useSessionApi } from "./session-api";

const missingEntry = "This history entry is not available. It may have been deleted.";

function statusOf(error: unknown) {
  return error instanceof ApiRequestError ? error.status : undefined;
}

function usePageSignal() {
  const controller = new AbortController();
  onCleanup(() => controller.abort());
  return controller.signal;
}

function EntryMetadata(props: { item: HistoryItem }) {
  const { kind, abstained, created_at } = props.item;
  return (
    <p>
      {kind === "search" ? "Evidence search" : abstained ? "Answer · Insufficient evidence" : "Answer"}
      {" · "}<time datetime={created_at}>{new Date(created_at).toLocaleString()}</time>
    </p>
  );
}

export function HistoryPage() {
  const api = useSessionApi();
  const signal = usePageSignal();
  const [page, setPage] = createSignal(1);
  const [state, setState] = createSignal<
    { kind: "loading" } | { kind: "ready"; list: HistoryList } | { kind: "error"; message: string }
  >({ kind: "loading" });

  async function load(nextPage: number) {
    if (signal.aborted) return;
    setPage(nextPage);
    setState({ kind: "loading" });
    try {
      const list = await readHistory(api, nextPage, signal);
      if (!signal.aborted) setState({ kind: "ready", list });
    } catch (error) {
      if (signal.aborted) return;
      const message = statusOf(error) === 403 ? deniedMessage : "Could not load search history. Try again.";
      setState({ kind: "error", message });
    }
  }

  queueMicrotask(() => void load(1));
  const list = () => {
    const current = state();
    return current.kind === "ready" ? current.list : undefined;
  };
  const failure = () => {
    const current = state();
    return current.kind === "error" ? current.message : undefined;
  };

  return (
    <main>
      <h1>Search history</h1>
      {state().kind === "loading" && <p role="status">Loading search history…</p>}
      {failure() && (
        <>
          <p class="error" role="alert">{failure()}</p>
          <button onClick={() => void load(page())}>Retry history</button>
        </>
      )}
      <Show when={list()} keyed>{result => result.items.length ? (
        <ul class="evidence-list">
          <For each={result.items}>{item => (
            <li>
              <h3><a href={`/history/${encodeURIComponent(item.id)}`}>{item.question}</a></h3>
              <EntryMetadata item={item} />
            </li>
          )}</For>
        </ul>
      ) : <p role="status">{page() === 1 ? "No saved history yet." : "No entries on this page."}</p>}</Show>
      <nav aria-label="History pages">
        {page() > 1 && (
          <button disabled={state().kind === "loading"} onClick={() => void load(page() - 1)}>Previous</button>
        )}
        <span>Page {page()}</span>
        {list()?.has_more && <button onClick={() => void load(page() + 1)}>Next</button>}
      </nav>
    </main>
  );
}

function HistoryEntry(props: { id: string }) {
  const api = useSessionApi();
  const signal = usePageSignal();
  const [entry, setEntry] = createSignal<HistoryDetail>();
  const [pending, setPending] = createSignal<"loading" | "deleting" | undefined>("loading");
  const [error, setError] = createSignal<{ message: string; retryRead?: boolean }>();
  const [deleted, setDeleted] = createSignal(false);

  async function load() {
    if (signal.aborted) return;
    setPending("loading");
    setError(undefined);
    try {
      const detail = await readHistoryDetail(api, props.id, signal);
      if (!signal.aborted) setEntry(detail);
    } catch (error) {
      if (signal.aborted) return;
      const status = statusOf(error);
      setError(status === 404 ? { message: missingEntry }
        : status === 403 ? { message: deniedMessage }
        : { message: "Could not load this history entry. Try again.", retryRead: true });
    } finally {
      if (!signal.aborted) setPending(undefined);
    }
  }

  async function remove() {
    if (signal.aborted || pending() || !entry() || !window.confirm("Permanently delete this saved history entry?")) return;
    setPending("deleting");
    setError(undefined);
    try {
      await deleteHistoryEntry(api, props.id, signal);
      if (signal.aborted) return;
      setEntry(undefined);
      setDeleted(true);
    } catch (error) {
      if (signal.aborted) return;
      const status = statusOf(error);
      if (status === 404 || status === 403) setEntry(undefined);
      setError({ message: status === 404 ? missingEntry : status === 403 ? deniedMessage
        : "Could not confirm deletion. Try again." });
    } finally {
      if (!signal.aborted) setPending(undefined);
    }
  }

  queueMicrotask(() => void load());

  return (
    <main>
      <h1>Saved history entry</h1>
      <p><a class="history-back" href="/history">Back to search history</a></p>
      {pending() === "loading" && <p role="status">Loading history entry…</p>}
      {pending() === "deleting" && <p role="status">Deleting history entry…</p>}
      {deleted() && <p role="status">History entry deleted.</p>}
      {error() && <p class="error" role="alert">{error()?.message}</p>}
      {error()?.retryRead && <button onClick={() => void load()}>Retry entry</button>}
      <Show when={entry()} keyed>{snapshot => (
        <>
          <h2>{snapshot.question}</h2>
          <EntryMetadata item={snapshot} />
          <p>This is the saved result. Source documents may no longer be available.</p>
          {snapshot.kind === "answer" ? <AnswerPanel state={{ kind: "result", response: snapshot.response }} />
            : snapshot.response.results.length ? (
              <section aria-labelledby="saved-evidence">
                <h2 id="saved-evidence">Saved evidence</h2>
                <EvidenceList evidence={snapshot.response.results} />
              </section>
            ) : <p>No matching evidence was found in the saved search.</p>}
          <button disabled={Boolean(pending())} onClick={() => void remove()}>Delete history entry</button>
        </>
      )}</Show>
    </main>
  );
}

export function HistoryDetailPage() {
  const params = useParams<{ id: string }>();
  return <Show when={params.id} keyed>{id => <HistoryEntry id={id} />}</Show>;
}
