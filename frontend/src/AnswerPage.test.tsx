import { cleanup, fireEvent, render, screen, within } from "@solidjs/testing-library";
import { flush } from "solid-js";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";
import type { AnswerResponse } from "./answer";

const request = vi.fn<typeof fetch>();
const ref = { document_id: "6f1c2a9e-4702-4a8f-a650-a61b84d36d5b", chunk_index: 3 };
const original = { ...ref, text: "  Sleep was recorded daily.\n\nOriginal text.", page: null, section: "Abstract", score: 0.87 };
const answer = {
  abstained: false,
  answer: "The trial measured sleep [1].",
  key_findings: [{ text: "Daily sleep records", citations: [1] }],
  citations: [{ ...ref, marker: 1, title: "Example trial", pmid: "123", url: "https://pubmed.ncbi.nlm.nih.gov/123/" }],
  chunks: [original],
} satisfies AnswerResponse;
const abstention = {
  abstained: true, reason: "insufficient_evidence", answer: null, key_findings: [], citations: [],
  chunks: [{ ...original, text: "Weak original evidence.", score: -2.4 }],
} satisfies AnswerResponse;

beforeEach(() => {
  request.mockReset();
  vi.stubGlobal("fetch", (url: string, init: RequestInit) => url === "/api/me"
    ? Promise.resolve(Response.json({ email: "admin@example.org", role: "admin" }))
    : request(url, init));
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  history.replaceState(null, "", "/answer");
});

afterEach(() => {
  cleanup();
  history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function input() {
  return screen.getByRole<HTMLInputElement>("textbox", { name: "Question" });
}

function button() {
  return screen.getByRole<HTMLButtonElement>("button", { name: "Get answer" });
}

async function openApp(heading: string) {
  render(() => <App />);
  await screen.findByRole("heading", { name: heading });
}

function submit(question: string) {
  fireEvent.input(input(), { target: { value: question } });
  fireEvent.click(button());
  flush();
}

function navigate(name: string) {
  fireEvent.click(screen.getByRole("link", { name }), { button: 0 });
  return screen.findByRole("heading", { name });
}

function deferResponse() {
  let respond!: (response: Response) => void;
  request.mockReturnValueOnce(new Promise<Response>(resolve => { respond = resolve; }));
  return respond;
}

it("posts only the question to Rust and shows progress until the cited answer arrives", async () => {
  const respond = deferResponse();
  await openApp("Ask a question");
  expect(screen.getByRole("heading", { name: "Ask a question" })).toBeTruthy();
  expect(request).not.toHaveBeenCalled();

  fireEvent.input(input(), { target: { value: "  What did the trial measure?  " } });
  const form = button().form!;
  fireEvent.submit(form);
  fireEvent.submit(form);
  flush();
  expect(request).toHaveBeenCalledExactlyOnceWith("/api/answer", expect.objectContaining({
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question: "What did the trial measure?" }),
  }));
  expect(screen.getByRole("status").textContent).toMatch(/Finding evidence and preparing an answer/);
  expect(input().readOnly).toBe(true);
  expect(button().disabled).toBe(true);
  fireEvent.submit(button().form!);
  expect(request).toHaveBeenCalledTimes(1);

  respond(Response.json(answer));
  const title = await screen.findByRole("heading", { name: "Example trial" });
  expect(screen.getByText("Question submitted: What did the trial measure?")).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Key findings" })).toBeTruthy();
  expect(title.closest("li")?.querySelector("blockquote")?.textContent).toBe(original.text);
  expect(screen.getByRole("link", { name: "PMID 123" }).getAttribute("href")).toBe(answer.citations[0].url);
  expect(screen.getAllByRole("link", { name: "View evidence 1" }).map(link => link.getAttribute("href")))
    .toEqual([`#${title.id}`, `#${title.id}`]);
  expect(button().disabled).toBe(false);
  expect(input().readOnly).toBe(false);
});

it("clears a previous answer on submit and displays retrieved evidence when the model abstains despite an above-cutoff chunk", async () => {
  request.mockResolvedValueOnce(Response.json(answer));
  const respond = deferResponse();
  await openApp("Ask a question");
  submit("What did the trial measure?");
  await screen.findByRole("heading", { name: "Answer" });

  submit("What was omitted?");
  expect(screen.queryByRole("heading", { name: "Answer" })).toBeNull();
  expect(screen.queryByRole("heading", { name: "Original evidence" })).toBeNull();
  respond(Response.json({ ...abstention, chunks: [original] }));
  await screen.findByText(/Insufficient evidence in the knowledge base/);
  const evidence = screen.getByRole("region", { name: "Retrieved evidence" });
  expect(evidence.querySelector("blockquote")?.textContent).toBe(original.text);
  expect(within(evidence).getByText("Score: 0.87")).toBeTruthy();
  expect(screen.getByRole("alert").textContent).toBe("");
  expect(screen.getByText("Question submitted: What was omitted?")).toBeTruthy();
});

it("rejects a whitespace-only question without contacting Rust", async () => {
  await openApp("Ask a question");
  submit("   ");
  expect(request).not.toHaveBeenCalled();
  expect(screen.getByRole("alert").textContent).toBe("Enter a question to get an answer.");
});

it.each([
  [422, "ai_rejected", "The AI service rejected the request."],
  [502, "ai_unavailable", "The AI service is not responding."],
  [504, "ai_timeout", "The AI service took too long to respond."],
] as const)("shows the Rust error on HTTP %i (%s) and allows retry", async (status, code, message) => {
  request.mockResolvedValueOnce(Response.json({ error: { code, message } }, { status }))
    .mockResolvedValueOnce(Response.json(answer));
  await openApp("Ask a question");
  const question = "What did the trial measure?";
  submit(question);
  await screen.findByText(message);
  expect(screen.getByRole("alert").textContent).toBe(message);
  expect(screen.getByRole("status").textContent).toBe("");
  expect(input().value).toBe(question);
  expect(button().disabled).toBe(false);

  fireEvent.click(button());
  await screen.findByRole("heading", { name: "Answer" });
  expect(request).toHaveBeenCalledTimes(2);
  expect(request.mock.calls[1][1]?.body).toBe(JSON.stringify({ question }));
  expect(screen.getByRole("alert").textContent).toBe("");
});

it("allows another request after the browser deadline aborts an unanswered request", async () => {
  const clock = new AbortController();
  request.mockImplementationOnce((_url, options) => new Promise((_resolve, reject) => {
    const signal = options!.signal!;
    signal.addEventListener("abort", () => reject(signal.reason), { once: true });
  })).mockResolvedValueOnce(Response.json(answer));
  await openApp("Ask a question");
  const deadline = vi.spyOn(AbortSignal, "timeout").mockReturnValueOnce(clock.signal);
  submit("What did the trial measure?");
  expect(deadline.mock.calls[0][0]).toBeGreaterThan(180_000);
  clock.abort(new DOMException("Deadline elapsed", "TimeoutError"));
  await screen.findByText("The answer request timed out. Try again.");
  expect(button().disabled).toBe(false);
  fireEvent.click(button());
  await screen.findByRole("heading", { name: "Answer" });
});

it.each([
  ["network failure", () => Promise.reject(new TypeError("Connection failed"))],
  ["non-JSON error", () => new Response("Bad gateway", { status: 502 })],
  ["incomplete abstention", () => Response.json({ ...abstention, answer: undefined })],
  ["malformed citation", () => Response.json({ ...answer, citations: [{ marker: 1 }] })],
] as const)("shows a fallback error for %s", async (_name, reply) => {
  request.mockImplementationOnce(async () => reply());
  await openApp("Ask a question");
  submit("What did the trial measure?");
  await screen.findByText(/Could not get an answer/);
  expect(screen.getByRole("status").textContent).toBe("");
  expect(screen.queryByRole("heading", { name: "Answer" })).toBeNull();
  expect(button().disabled).toBe(false);
});

it("navigates between search and answers, aborting and ignoring a late response from the old page", async () => {
  history.replaceState(null, "", "/search");
  const respond = deferResponse();
  request.mockResolvedValueOnce(Response.json(abstention));
  await openApp("Evidence search");
  expect(screen.getByRole("heading", { name: "Evidence search" })).toBeTruthy();
  await navigate("Ask a question");
  expect(location.pathname).toBe("/answer");
  submit("First question");
  const oldSignal = request.mock.calls[0][1]?.signal;

  await navigate("Evidence search");
  expect(location.pathname).toBe("/search");
  expect(oldSignal?.aborted).toBe(true);
  await navigate("Ask a question");
  submit("Second question");
  await screen.findByText(/Insufficient evidence in the knowledge base/);

  const late = Response.json(answer);
  const decoded = vi.spyOn(late, "json");
  respond(late);
  await vi.waitFor(() => expect(decoded).toHaveBeenCalled());
  await decoded.mock.results[0].value;
  flush();
  expect(screen.getByRole("status").textContent).toMatch(/Insufficient evidence/);
  expect(screen.getByText("Question submitted: Second question")).toBeTruthy();
  expect(screen.queryByRole("heading", { name: "Answer" })).toBeNull();
  expect(screen.getByRole("alert").textContent).toBe("");
});
