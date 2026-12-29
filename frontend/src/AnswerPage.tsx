import { createSignal, onCleanup } from "solid-js";
import { AnswerPanel } from "./AnswerPanel";
import { AnswerRequestError, requestAnswer, type AnswerPanelState } from "./answer";
import { ApiRequestError } from "./api";
import { useSessionApi } from "./session-api";

export function AnswerPage() {
  const request = useSessionApi();
  const [state, setState] = createSignal<{ panel: AnswerPanelState; question?: string }>({
    panel: { kind: "idle" },
  });
  const page = new AbortController();
  onCleanup(() => page.abort());
  const pending = () => state().panel.kind === "loading";
  let inFlight = false;

  async function submit(form: HTMLFormElement) {
    if (page.signal.aborted || inFlight) return;
    const question = String(new FormData(form).get("question") ?? "").trim();
    if (!question) {
      setState({ panel: { kind: "error", message: "Enter a question to get an answer." } });
      return;
    }

    inFlight = true;
    setState({ question, panel: { kind: "loading" } });
    try {
      const response = await requestAnswer(request, question, page.signal);
      if (!page.signal.aborted) setState({ question, panel: { kind: "result", response } });
    } catch (error) {
      if (page.signal.aborted) return;
      const message = error instanceof AnswerRequestError ||
        (error instanceof ApiRequestError && (error.code || error.status === 403))
        ? error.message
        : "Could not get an answer. Check the connection and try again.";
      setState({ panel: { kind: "error", message } });
    } finally {
      inFlight = false;
    }
  }

  return (
    <main>
      <h1>Ask a question</h1>
      <p id="answer-guidance">Ask about the medical literature. Do not enter patient information. A response can take a few minutes.</p>
      <form onSubmit={event => {
        event.preventDefault();
        void submit(event.currentTarget);
      }}>
        <label>
          Question
          <input name="question" type="text" required readonly={pending()} aria-describedby="answer-guidance" />
        </label>
        <button disabled={pending()}>Get answer</button>
      </form>
      {state().question && <p>Question submitted: {state().question}</p>}
      <AnswerPanel state={state().panel} />
    </main>
  );
}
