import { cleanup, fireEvent, render, screen, within } from "@solidjs/testing-library";
import { flush } from "solid-js";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";

const request = vi.fn();
const passage = {
  document_id: "6f1c2a9e-3b7d-4c55-9a51-2f0d8e7b1c44",
  title: "Test article",
  pmid: "12345678",
  url: "https://pubmed.ncbi.nlm.nih.gov/12345678/",
  journal: "Test Journal",
  year: 2020,
  text: "  First line.\n\nEvidence with <em>literal markup</em> and  spaces.",
  section: "Abstract",
  score: 0,
};

const pdfQuote = "  First line on the third page.\n\nThe original quote has  spaces.";

beforeEach(() => {
  request.mockReset();
  vi.stubGlobal("fetch", (url: string, init: RequestInit) => url === "/api/me"
    ? Promise.resolve(Response.json({ email: "admin@example.org", role: "admin" }))
    : request(url, init));
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  history.replaceState(null, "", "/search");
});

afterEach(() => {
  cleanup();
  history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function openApp(heading: string) {
  render(() => <App />);
  await screen.findByRole("heading", { name: heading });
}

function submit(question: string) {
  const input = screen.getByRole("searchbox", { name: "Question" });
  fireEvent.input(input, { target: { value: question } });
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
  flush();
}

it("opens /search directly, sends the authenticated JSON request, and renders chunks in server order", async () => {
  let respond!: (response: Response) => void;
  request.mockReturnValueOnce(new Promise<Response>(resolve => { respond = resolve; }));
  await openApp("Evidence search");
  expect(screen.getByRole("heading", { name: "Evidence search" })).toBeTruthy();
  expect(screen.getByText(/clinical judgment, not diagnosis/)).toBeTruthy();
  expect(request).not.toHaveBeenCalled();

  submit("  What does the literature report?  ");
  expect(request).toHaveBeenCalledExactlyOnceWith("/api/search", expect.objectContaining({
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query: "What does the literature report?", top_k: 8 }),
  }));
  expect(screen.getByRole("status").textContent).toBe("Searching for evidence…");
  const button = screen.getByRole<HTMLButtonElement>("button", { name: "Search" });
  expect(button.disabled).toBe(true);
  fireEvent.submit(button.form!);
  expect(request).toHaveBeenCalledTimes(1);

  respond(Response.json({ results: [
    { ...passage, page: null },
    { ...passage, text: "Another chunk from the same article.", section: "Methods", score: 0.9 },
    {
      ...passage, title: "Test PDF", pmid: null, url: null, journal: null, year: null,
      page: 3, section: null, text: pdfQuote, score: undefined,
    },
  ] }));
  const list = await screen.findByRole("list");
  expect(screen.getByRole("status").textContent).toBe("3 evidence passages found.");
  expect(button.disabled).toBe(false);
  const [first, second, third] = within(list).getAllByRole("listitem");
  expect(first.querySelector("blockquote")?.textContent).toBe(passage.text);
  expect(first.querySelector("em")).toBeNull();
  expect(second.querySelector("blockquote")?.textContent).toBe("Another chunk from the same article.");
  expect(within(first).getByRole("heading", { name: "Test article" })).toBeTruthy();
  expect(within(first).getByRole("link", { name: "PMID 12345678" }).getAttribute("href")).toBe(passage.url);
  expect(within(first).getByText("Test Journal · 2020")).toBeTruthy();
  expect(within(first).getByText("Section: Abstract")).toBeTruthy();
  expect(within(first).getByText("Score: 0")).toBeTruthy();
  expect(within(third).getByRole("heading", { name: "Test PDF" })).toBeTruthy();
  expect(within(first).queryByText(/^Page /)).toBeNull();
  expect(within(second).queryByText(/^Page /)).toBeNull();
  expect(within(third).getByText("Page 3")).toBeTruthy();
  expect(third.querySelector("blockquote")?.textContent).toBe(pdfQuote);
  expect(within(third).queryByRole("link")).toBeNull();
  expect(within(third).queryByText(/Section:|Score:/)).toBeNull();
  expect(screen.getByText(/clinical judgment, not diagnosis/)).toBeTruthy();
});

it("navigates to search from the service status page", async () => {
  history.replaceState(null, "", "/");
  request.mockResolvedValueOnce(Response.json({ status: "ok", db: true, ai: true }));
  await openApp("Service status");
  const link = await screen.findByRole("link", { name: "Evidence search" });
  expect(link.getAttribute("href")).toBe("/search");
  fireEvent.click(link, { button: 0 });
  await screen.findByRole("heading", { name: "Evidence search" });
  expect(location.pathname).toBe("/search");
  expect(request).toHaveBeenCalledTimes(1);
});

it("rejects a whitespace-only question without sending a request", async () => {
  await openApp("Evidence search");
  submit("   ");
  expect(screen.getByRole("alert").textContent).toBe("Enter a question to search for evidence.");
  expect(request).not.toHaveBeenCalled();
});

it("announces when no matching evidence was found", async () => {
  request.mockResolvedValueOnce(Response.json({ results: [] }));
  await openApp("Evidence search");
  submit("A question without matches");
  await screen.findByText("No matching evidence was found in the knowledge base.");
  expect(screen.queryByRole("list")).toBeNull();
  expect(screen.getByRole("alert").textContent).toBe("");
});

it.each([
  ["evidence", [passage], "1 evidence passage found."],
  ["no matches", [], "No matching evidence was found in the knowledge base."],
] as const)("labels %s with the submitted question after an in-flight edit", async (_name, results, status) => {
  let respond!: (response: Response) => void;
  request.mockReturnValueOnce(new Promise<Response>(resolve => { respond = resolve; }));
  await openApp("Evidence search");
  submit("  Original question  ");

  const input = screen.getByRole<HTMLInputElement>("searchbox", { name: "Question" });
  fireEvent.input(input, { target: { value: "Unsaved draft question" } });
  respond(Response.json({ results }));

  await screen.findByText(status);
  expect(screen.getByText("Results for: Original question")).toBeTruthy();
  expect(screen.queryByText("Results for: Unsaved draft question")).toBeNull();
  expect(input.value).toBe("Unsaved draft question");
  expect(request).toHaveBeenCalledTimes(1);
});

it("removes previous evidence while loading and shows the API message on failure", async () => {
  let respond!: (response: Response) => void;
  request.mockResolvedValueOnce(Response.json({ results: [passage] }))
    .mockReturnValueOnce(new Promise<Response>(resolve => { respond = resolve; }))
    .mockResolvedValueOnce(Response.json({ results: [] }));
  await openApp("Evidence search");
  submit("First question");
  await screen.findByRole("heading", { name: "Test article" });

  submit("Second question");
  expect(screen.getByRole("status").textContent).toBe("Searching for evidence…");
  expect(screen.queryByRole("list")).toBeNull();
  respond(Response.json({
    error: { code: "ai_unavailable", message: "The AI service is not responding." },
  }, { status: 502 }));
  const message = await screen.findByText("The AI service is not responding.");
  expect(screen.getByRole("alert").contains(message)).toBe(true);
  expect(screen.queryByRole("list")).toBeNull();
  expect(screen.getByText(/clinical judgment, not diagnosis/)).toBeTruthy();

  submit("Try again");
  await screen.findByText("No matching evidence was found in the knowledge base.");
  expect(screen.getByRole("alert").textContent).toBe("");
});

it.each([
  ["network failure", () => Promise.reject(new TypeError("Connection failed"))],
  ["non-JSON HTTP error", () => new Response("Bad gateway", { status: 502 })],
  ["malformed evidence", () => Response.json({ results: [passage, { text: "Unverified" }] })],
  ["a zero-based page", () => Response.json({ results: [{ ...passage, page: 0 }] })],
] as const)("shows a fallback error without evidence on %s", async (_name, reply) => {
  request.mockImplementationOnce(reply);
  await openApp("Evidence search");
  submit("A question");
  const message = await screen.findByText(/Could not complete the search/);
  expect(screen.getByRole("alert").contains(message)).toBe(true);
  expect(screen.queryByRole("list")).toBeNull();
});

it("aborts the request when leaving the search page", async () => {
  request.mockReturnValueOnce(new Promise<Response>(() => {}));
  await openApp("Evidence search");
  submit("A question");
  fireEvent.click(screen.getByRole("link", { name: "PubMed import" }), { button: 0 });
  await screen.findByRole("heading", { name: "PubMed import" });
  expect(request.mock.calls[0][1].signal.aborted).toBe(true);
});
