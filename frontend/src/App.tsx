import { createRouter } from "@solidjs/router";
import { createSignal } from "solid-js";
import { AnswerPage } from "./AnswerPage";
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

const Router = createRouter({
  routes: [
    { path: "/", component: ServiceStatus },
    { path: "/search", component: SearchPage },
    { path: "/answer", component: AnswerPage },
    { path: "/import", component: ImportPage },
    { path: "/upload", component: UploadPage },
  ],
});

export function App() {
  return (
    <Router>
      {(props) => (
        <>
          <header>
            <strong>MedNexus</strong>
            <nav>
              <a href="/">Service status</a>
              <a href="/search">Evidence search</a>
              <a href="/answer">Ask a question</a>
              <a href="/import">PubMed import</a>
              <a href="/upload">PDF upload</a>
            </nav>
          </header>
          {props.children}
          <footer>Clinical decision support, not diagnosis.</footer>
        </>
      )}
    </Router>
  );
}
