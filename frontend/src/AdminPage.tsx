import { createSignal, For, onCleanup, Show } from "solid-js";
import { deleteDocument, promoteUser, readAdminDocuments, readAdminUsers } from "./admin";
import { ApiRequestError, deniedMessage, requestApi } from "./api";
import { useSessionApi } from "./session-api";

type AdminListProps<Row> = {
  name: "users" | "documents";
  api: typeof requestApi;
  signal: AbortSignal;
  read: (api: typeof requestApi, signal: AbortSignal) => Promise<Row[]>;
  change: (api: typeof requestApi, signal: AbortSignal, id: string) => Promise<void>;
  target: (row: Row) => string;
  detail: (row: Row) => string;
  action: string;
  retry: string;
  allowed?: (row: Row) => boolean;
  confirmation: (target: string) => string;
  success: (target: string) => string;
  failure: (target: string, status?: number) => string;
};

function AdminList<Row extends { id: string }>(props: AdminListProps<Row>) {
  const [rows, setRows] = createSignal<Row[]>();
  const [pending, setPending] = createSignal(`Loading ${props.name}…`);
  const [notice, setNotice] = createSignal("");
  const [failure, setFailure] = createSignal<{ message: string; retryId?: string }>();
  let working = false;

  async function load() {
    setRows(undefined);
    setFailure(undefined);
    setPending(`Loading ${props.name}…`);
    try {
      const next = await props.read(props.api, props.signal);
      if (!props.signal.aborted) setRows(next);
    } catch {
      if (!props.signal.aborted) setFailure({ message: `Could not load ${props.name}.` });
    }
  }

  async function refresh() {
    if (working || props.signal.aborted) return;
    working = true;
    await load();
    working = false;
    setPending("");
  }

  async function update(row: Row) {
    if (working || props.signal.aborted || (props.allowed && !props.allowed(row))) return;
    const target = props.target(row);
    if (!window.confirm(props.confirmation(target))) return;

    working = true;
    setFailure(undefined);
    setNotice("");
    setPending(`Updating ${target}…`);
    try {
      await props.change(props.api, props.signal, row.id);
      if (props.signal.aborted) return;
      setNotice(props.success(target));
      await load();
    } catch (error) {
      if (props.signal.aborted) return;
      const status = error instanceof ApiRequestError ? error.status : undefined;
      if (status === 404 && props.name === "users") {
        setRows(undefined);
        setFailure({ message: `${target} was not found. Reload users to see the current list.` });
      } else {
        setFailure({ message: props.failure(target, status), retryId: row.id });
      }
    } finally {
      working = false;
      setPending("");
    }
  }

  queueMicrotask(() => void refresh());

  return (
    <section aria-labelledby={`admin-${props.name}`}>
      <h2 id={`admin-${props.name}`}>{props.name === "users" ? "Users" : "Documents"}</h2>
      {notice() && <p role="status">{notice()}</p>}
      {pending() && <p role="status">{pending()}</p>}
      {failure() && <p role="alert" class="error">{failure()?.message}</p>}
      {failure() && !rows() && !pending() && (
        <button onClick={() => void refresh()}>Reload {props.name}</button>
      )}
      <Show when={rows()}>{items => (
        items().length ? (
          <ul class="evidence-list">
            <For each={items()}>{row => (
              <li>
                <h3>{props.target(row)}</h3>
                <p>{props.detail(row)}</p>
                {(!props.allowed || props.allowed(row)) && (
                  <button disabled={Boolean(pending())} onClick={() => void update(row)}>
                    {failure()?.retryId === row.id ? props.retry : props.action}
                  </button>
                )}
              </li>
            )}</For>
          </ul>
        ) : <p>No {props.name}.</p>
      )}</Show>
    </section>
  );
}

export function AdminPage() {
  const sessionApi = useSessionApi();
  const [denied, setDenied] = createSignal(false);
  const controller = new AbortController();
  onCleanup(() => controller.abort());

  const api: typeof requestApi = async (path, init) => {
    try {
      return await sessionApi(path, init);
    } catch (error) {
      if (!controller.signal.aborted && error instanceof ApiRequestError && error.status === 403) {
        controller.abort();
        setDenied(true);
      }
      throw error;
    }
  };

  return (
    <main>
      <h1>Administration</h1>
      <Show when={!denied()} fallback={<p role="alert" class="error">{deniedMessage}</p>}>
        <AdminList name="users" api={api} signal={controller.signal}
          read={readAdminUsers} change={promoteUser}
          target={user => user.email} detail={user => `Role: ${user.role}`}
          allowed={user => user.role === "user"} action="Promote to admin" retry="Retry promotion"
          confirmation={target => `Promote ${target} to admin?`}
          success={target => `${target} is now an admin.`}
          failure={target => `Could not confirm promotion for ${target}. You can retry.`}
        />
        <AdminList name="documents" api={api} signal={controller.signal}
          read={readAdminDocuments} change={deleteDocument}
          target={doc => `${doc.title} (${doc.id})`}
          detail={doc => `Source: ${doc.source === "pdf" ? "PDF" : "PubMed"}`}
          action="Delete document" retry="Retry deletion"
          confirmation={target => `Delete ${target} from the shared knowledge base?`}
          success={target => `${target} is no longer in the shared knowledge base.`}
          failure={(target, status) => status === 409
            ? `An ingest job is running. Retry deleting ${target} after the job finishes.`
            : `Could not confirm deletion of ${target}. Cleanup may be incomplete. You can retry.`}
        />
      </Show>
    </main>
  );
}
