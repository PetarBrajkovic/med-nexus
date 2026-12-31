import { createRouter, useLocation, useNavigate } from "@solidjs/router";
import { createEffect, createSignal, Show, useContext } from "solid-js";
import { LoginForm, RegisterForm } from "./AccountForms";
import { ApiRequestError, requestApi } from "./api";
import { createSession, Session } from "./session";
import { SessionApi } from "./session-api";
import { AdminPage } from "./AdminPage";
import { AnswerPage } from "./AnswerPage";
import { AuditPage } from "./AuditPage";
import { HistoryDetailPage, HistoryPage } from "./HistoryPage";
import { ImportPage } from "./ImportPage";
import { SearchPage } from "./SearchPage";
import { UploadPage } from "./UploadPage";

type Health = { db: boolean; ai: boolean };
type Check = "checking" | "failed" | Health;

async function readHealth(): Promise<Health> {
  const response = await fetch("/api/health", {
    cache: "no-store",
    signal: AbortSignal.timeout(65_000),
  });
  if (!response.ok) throw new Error("Health request failed");
  const data = await response.json();
  if (data?.status !== "ok" || typeof data.db !== "boolean" || typeof data.ai !== "boolean") {
    throw new Error("Invalid health response");
  }
  return data;
}

function availability(check: Check, service: "rust" | keyof Health) {
  if (check === "checking") return "Checking…";
  if (check === "failed") return service === "rust" ? "Check failed" : "Unknown";
  return service === "rust" || check[service] ? "Reachable" : "Unavailable";
}

function ServiceRow(props: { label: string; status: string }) {
  return (
    <div>
      <dt>{props.label}</dt>
      <dd data-status={props.status}>{props.status}</dd>
    </div>
  );
}

function ServiceStatus() {
  const [check, setCheck] = createSignal<Check>("checking");

  async function load() {
    try {
      setCheck(await readHealth());
    } catch {
      setCheck("failed");
    }
  }

  function refresh() {
    setCheck("checking");
    void load();
  }

  void load();

  return (
    <main>
      <div class="toolbar">
        <h1>Service status</h1>
        <button disabled={check() === "checking"} onClick={refresh}>Refresh</button>
      </div>
      <section aria-label="Health checks" aria-live="polite" aria-atomic="true">
        <dl>
          <ServiceRow label="Rust API" status={availability(check(), "rust")} />
          <ServiceRow label="MySQL database" status={availability(check(), "db")} />
          <ServiceRow label="Python AI service" status={availability(check(), "ai")} />
        </dl>
        {check() === "failed" && (
          <p class="error">Could not verify the Rust API. Check the connection and refresh.</p>
        )}
      </section>
      <p>The AI check only confirms that Python responds. It does not test retrieval.</p>
    </main>
  );
}

function ProtectedPage(props: { page: typeof SearchPage; adminFeature?: string }) {
  const session = useContext(Session);
  const navigate = useNavigate();
  createEffect(() => session.state().kind, kind => {
    if (kind === "guest") void navigate("/login", { replace: true });
  });

  return (
    <Show when={session.identity()} keyed fallback={
      <main>
        {session.state().kind === "checking" && <p role="status">Checking your session…</p>}
      </main>
    }>{user => {
      if (props.adminFeature && user.role !== "admin") {
        return <main><h1>Access denied</h1><p>{props.adminFeature} requires an admin account.</p></main>;
      }
      const request: typeof requestApi = async (path, init) => {
        try {
          return await requestApi(path, init);
        } catch (error) {
          if (error instanceof ApiRequestError && error.status === 401 && !init?.signal?.aborted) {
            session.expire(user);
          }
          throw error;
        }
      };
      return <SessionApi value={request}><props.page /></SessionApi>;
    }}</Show>
  );
}

function AccountPage(props: { mode: "login" | "register" }) {
  const session = useContext(Session);
  const navigate = useNavigate();
  const location = useLocation();
  const state = session.state;
  const notice = () => {
    const current = state();
    return current.kind === "guest" ? current.notice : undefined;
  };

  createEffect(() => state().kind, kind => {
    if (kind === "signed-in") void navigate("/search", { replace: true });
  });

  return (
    <Show when={state().kind === "guest"} fallback={
      <main>{state().kind === "checking" && <p role="status">Checking your session…</p>}</main>
    }>
      <main>
        {props.mode === "login" ? (
          <>
            <h1>Log in</h1>
            {notice() && <p role="status">{notice()}</p>}
            <LoginForm onSubmit={credentials => session.submit("login", credentials)} />
          </>
        ) : (
          <>
            <h1>Create account</h1>
            <RegisterForm onSubmit={async credentials => {
              await session.submit("register", credentials);
              if (location.pathname === "/register") void navigate("/login", { replace: true });
            }} />
          </>
        )}
      </main>
    </Show>
  );
}

function Header() {
  const session = useContext(Session);
  const navigate = useNavigate();
  const [signingOut, setSigningOut] = createSignal(false);
  const [logoutError, setLogoutError] = createSignal("");
  const current = session.state;
  const sessionError = () => {
    const state = current();
    return state.kind === "unavailable" ? state.message : undefined;
  };

  async function signOut() {
    if (signingOut()) return;
    setSigningOut(true);
    setLogoutError("");
    try {
      await session.signOut();
      void navigate("/login", { replace: true });
    } catch (error) {
      setLogoutError(error instanceof ApiRequestError && error.status === 403
        ? error.message : "Could not log out. Try again.");
    } finally {
      setSigningOut(false);
    }
  }

  return (
    <header>
      <strong>MedNexus</strong>
      <nav aria-label="Main navigation">
        <a href="/">Service status</a>
        <Show when={session.identity()}>{user => (
          <>
            <a href="/search">Evidence search</a>
            <a href="/answer">Ask a question</a>
            <a href="/history">Search history</a>
            {user().role === "admin" && (
              <>
                <a href="/import">PubMed import</a>
                <a href="/admin">Administration</a>
                <a href="/audit">Audit log</a>
              </>
            )}
            <a href="/upload">PDF upload</a>
          </>
        )}</Show>
        {current().kind === "guest" && <><a href="/login">Log in</a><a href="/register">Create account</a></>}
      </nav>
      <Show when={session.identity()}>{user => (
        <div class="session-controls">
          <span>{user().email}</span>
          <button disabled={signingOut()} onClick={signOut}>Log out</button>
          {logoutError() && <span role="alert">{logoutError()}</span>}
        </div>
      )}</Show>
      {sessionError() && (
        <div class="session-controls">
          <span role="alert">{sessionError()}</span>
          <button onClick={session.retryRestore}>Retry session check</button>
        </div>
      )}
    </header>
  );
}

const Router = createRouter({
  routes: [
    { path: "/", component: ServiceStatus },
    { path: "/login", component: () => <AccountPage mode="login" /> },
    { path: "/register", component: () => <AccountPage mode="register" /> },
    { path: "/search", component: () => <ProtectedPage page={SearchPage} /> },
    { path: "/answer", component: () => <ProtectedPage page={AnswerPage} /> },
    { path: "/history", component: () => <ProtectedPage page={HistoryPage} /> },
    { path: "/history/:id", component: () => <ProtectedPage page={HistoryDetailPage} /> },
    { path: "/import", component: () => <ProtectedPage page={ImportPage} adminFeature="PubMed import" /> },
    { path: "/admin", component: () => <ProtectedPage page={AdminPage} adminFeature="Administration" /> },
    { path: "/audit", component: () => <ProtectedPage page={AuditPage} adminFeature="The audit log" /> },
    { path: "/upload", component: () => <ProtectedPage page={UploadPage} /> },
  ],
});

export function App() {
  const session = createSession();
  return (
    <Session value={session}>
      <Router>
        {(props) => (
          <>
            <Header />
            {props.children}
            <footer>Clinical decision support, not diagnosis.</footer>
          </>
        )}
      </Router>
    </Session>
  );
}
