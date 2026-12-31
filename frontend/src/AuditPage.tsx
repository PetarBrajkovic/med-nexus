import { createSignal, For, onCleanup, Show, useContext } from "solid-js";
import { ApiRequestError } from "./api";
import { readAudit, type AuditList } from "./audit";
import { Session } from "./session";
import { useSessionApi } from "./session-api";

export function AuditPage() {
  const api = useSessionApi();
  const session = useContext(Session);
  const user = session.identity();
  const controller = new AbortController();
  const { signal } = controller;
  onCleanup(() => controller.abort());

  const [page, setPage] = createSignal(1);
  const [state, setState] = createSignal<
    { kind: "loading" } | { kind: "ready"; list: AuditList } | { kind: "failed" }
  >({ kind: "loading" });

  async function load(nextPage: number) {
    if (signal.aborted) return;
    setPage(nextPage);
    setState({ kind: "loading" });
    try {
      const list = await readAudit(api, nextPage, signal);
      if (!signal.aborted) setState({ kind: "ready", list });
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof ApiRequestError && error.status === 403 && user) {
        session.revokeAdminAccess(user);
      } else {
        setState({ kind: "failed" });
      }
    }
  }

  queueMicrotask(() => void load(1));
  const list = () => {
    const current = state();
    return current.kind === "ready" ? current.list : undefined;
  };

  return (
    <main>
      <h1>Audit log</h1>
      <p>Newest first. Timestamps are in UTC.</p>
      {state().kind === "loading" && <p role="status">Loading audit log…</p>}
      {state().kind === "failed" && (
        <>
          <p class="error" role="alert">Could not load the audit log. Try again.</p>
          <button onClick={() => void load(page())}>Retry audit log</button>
        </>
      )}
      <Show when={list()} keyed>{result => result.items.length ? (
        <ul class="evidence-list" aria-label="Audit events">
          <For each={result.items}>{item => (
            <li>
              <h2>{item.action}</h2>
              <p><time datetime={item.created_at}>{item.created_at}</time></p>
              <p>Actor ID: {item.actor_user_id ?? "—"}</p>
              <p>Target type: {item.target_type ?? "—"}</p>
              <p>Target ID: {item.target_id ?? "—"}</p>
            </li>
          )}</For>
        </ul>
      ) : <p role="status">{page() === 1 ? "No audit events yet." : "No audit events on this page."}</p>}</Show>
      <nav aria-label="Audit log pages">
        {page() > 1 && (
          <button disabled={state().kind === "loading"} onClick={() => void load(page() - 1)}>Previous</button>
        )}
        <span>Page {page()}</span>
        {list()?.has_more && <button onClick={() => void load(page() + 1)}>Next</button>}
      </nav>
    </main>
  );
}
