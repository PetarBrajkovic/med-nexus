import { cleanup, fireEvent, render, screen } from "@solidjs/testing-library";
import { createRoot, flush } from "solid-js";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";
import type { AnswerResponse } from "./answer";
import type { HistoryItem } from "./history";
import { createSession } from "./session";

const request = vi.fn<typeof fetch>();
const confirm = vi.fn<typeof window.confirm>();
const pageOne = "/api/history?page=1&page_size=20";
const pageTwo = "/api/history?page=2&page_size=20";
const answerItem = {
  id: "9007199254740993", kind: "answer", question: "What did the trial measure?",
  abstained: false, created_at: "2026-12-26T12:00:00Z",
} satisfies HistoryItem;
const searchItem = { ...answerItem, id: "saved#search", kind: "search", question: "Find sleep studies" } satisfies HistoryItem;
const answerPath = `/api/history/${answerItem.id}`;
const searchPath = "/api/history/saved%23search";
const document = { id: "fbd94c90-5ca0-4cd2-807f-e65603ee37a2", title: "Original trial", source: "pdf" };
const reference = { document_id: document.id, chunk_index: 3 };
const chunk = { ...reference, text: "  Sleep was recorded daily.\n\nOriginal passage.", section: "Methods", page: 2, score: 0.87 };
const searchEvidence = { ...chunk, title: document.title, pmid: null, url: null, journal: null, year: null };
const answer = {
  abstained: false,
  answer: "The trial measured sleep duration [1].",
  key_findings: [{ text: "Sleep records were kept daily.", citations: [1] }],
  citations: [{ ...reference, marker: 1, title: document.title, pmid: null, url: null }],
  chunks: [chunk],
} satisfies AnswerResponse;
const detail = () => Response.json({ ...answerItem, response: answer });
const list = (items: HistoryItem[] = [], hasMore = false) => Response.json({ items, has_more: hasMore });
const identity = (email = "reader@example.org", role = "user") => Response.json({ email, role });
const failure = (status: number) => Response.json({ error: { code: "failed", message: "Server error details" } }, { status });
const noContent = () => new Response(null, { status: 204 });
const calls = () => request.mock.calls.map(([path, init]) => [init?.method ?? "GET", path]);

beforeEach(() => {
  vi.stubGlobal("fetch", request.mockReset());
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  vi.spyOn(window, "confirm").mockImplementation(confirm.mockReset().mockReturnValue(true));
});

afterEach(() => {
  cleanup();
  history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function open(path = "/history") {
  history.replaceState(null, "", path);
  render(() => <App />);
}

async function link(name: string) {
  fireEvent.click(await screen.findByRole("link", { name }), { button: 0 });
}

async function button(name: string) {
  fireEvent.click(await screen.findByRole("button", { name }));
}

it("renders the same saved answer and original evidence after the admin deletes its source", async () => {
  let sourceExists = true;
  const sourcePath = `/api/admin/documents/${document.id}`;
  request.mockImplementation(async (path, init) => {
    switch (path) {
      case "/api/me": return identity("admin@example.org", "admin");
      case "/api/admin/users": return Response.json({ users: [] });
      case "/api/admin/documents": return Response.json({ documents: sourceExists ? [document] : [] });
      case sourcePath:
        expect(init?.method).toBe("DELETE");
        sourceExists = false;
        return noContent();
      case pageOne: return list([answerItem]);
      case answerPath: return detail();
      default: throw new Error(`Unexpected request: ${path}`);
    }
  });
  open(`/history/${answerItem.id}`);
  async function shownSnapshot() {
    const evidence = await screen.findByRole("heading", { name: document.title });
    const citation = screen.getAllByRole("link", { name: "View evidence 1" })[0];
    fireEvent.click(citation);
    expect(evidence.ownerDocument.activeElement).toBe(evidence);
    return screen.getByRole("region", { name: "Answer and evidence" }).textContent;
  }
  const before = await shownSnapshot();
  expect(before).toContain(answer.answer);
  expect(before).toContain(answer.key_findings[0].text);
  expect(before).toContain(chunk.text);
  await link("Administration");
  await button("Delete document");
  await screen.findByText("No documents.");
  expect(sourceExists).toBe(false);

  const afterDeletion = request.mock.calls.length;
  await link("Search history");
  await link(answerItem.question);
  expect(await shownSnapshot()).toBe(before);
  expect(screen.getByText(/Source documents may no longer be available/)).toBeTruthy();
  expect(calls().slice(afterDeletion)).toEqual([["GET", pageOne], ["GET", answerPath]]);
});

it("pages through saved searches and renders their evidence without a new search", async () => {
  request.mockResolvedValueOnce(identity())
    .mockResolvedValueOnce(list([answerItem], true))
    .mockResolvedValueOnce(failure(400))
    .mockResolvedValueOnce(list([searchItem]))
    .mockResolvedValueOnce(list([answerItem], true))
    .mockResolvedValueOnce(list([searchItem]))
    .mockResolvedValueOnce(Response.json({ ...searchItem, response: { results: [searchEvidence] } }));
  open();
  const newest = await screen.findByRole("link", { name: answerItem.question });
  const time = newest.closest("li")?.querySelector("time");
  expect(time?.getAttribute("datetime")).toBe(answerItem.created_at);
  expect(screen.queryByRole("button", { name: "Previous" })).toBeNull();
  await button("Next");
  expect((await screen.findByRole("alert")).textContent).toContain("Could not load search history");
  expect(screen.queryByRole("link", { name: answerItem.question })).toBeNull();
  await button("Retry history");
  await screen.findByRole("link", { name: searchItem.question });
  expect(screen.queryByRole("button", { name: "Next" })).toBeNull();
  expect(screen.getByText("Page 2")).toBeTruthy();
  await button("Previous");
  await screen.findByRole("link", { name: answerItem.question });
  await button("Next");
  await link(searchItem.question);
  const savedEvidence = await screen.findByRole("region", { name: "Saved evidence" });
  expect(savedEvidence.querySelector("blockquote")?.textContent).toBe(chunk.text);
  expect(location.pathname).toBe("/history/saved%23search");
  expect(calls().map(([, path]) => path)).toEqual(["/api/me", pageOne, pageTwo, pageTwo, pageOne, pageTwo, searchPath]);
});

it("retries a failed detail read and shows the saved abstention and its evidence", async () => {
  request.mockResolvedValueOnce(identity())
    .mockRejectedValueOnce(new TypeError("Connection failed"))
    .mockResolvedValueOnce(Response.json({ ...answerItem, abstained: true, response: {
      abstained: true, reason: "insufficient_evidence", answer: null, key_findings: [], citations: [], chunks: [chunk],
    } }));
  open(`/history/${answerItem.id}`);
  expect((await screen.findByRole("alert")).textContent).toContain("Could not load this history entry");
  expect(screen.queryByRole("button", { name: "Delete history entry" })).toBeNull();
  await button("Retry entry");
  await screen.findByText("Insufficient evidence in the knowledge base to answer this question.");
  const evidence = screen.getByRole("region", { name: "Retrieved evidence" });
  expect(evidence.querySelector("blockquote")?.textContent).toBe(chunk.text);
  expect(screen.queryByRole("heading", { name: "Answer" })).toBeNull();
});

it("cancels deletion, preserves the entry on a failed delete and removes it on confirmed success", async () => {
  request.mockResolvedValueOnce(identity()).mockResolvedValueOnce(list([answerItem]))
    .mockResolvedValueOnce(detail()).mockResolvedValueOnce(failure(500))
    .mockResolvedValueOnce(noContent()).mockResolvedValueOnce(list());
  confirm.mockReturnValueOnce(false);
  open();
  await link(answerItem.question);
  await button("Delete history entry");
  expect(request).toHaveBeenCalledTimes(3);
  await button("Delete history entry");
  await screen.findByText("Could not confirm deletion. Try again.");
  expect(screen.getByRole("heading", { name: answerItem.question })).toBeTruthy();
  expect(screen.queryByText("History entry deleted.")).toBeNull();
  await button("Delete history entry");
  await screen.findByText("History entry deleted.");
  expect(screen.queryByRole("heading", { name: answerItem.question })).toBeNull();
  expect(screen.queryByRole("region", { name: "Answer and evidence" })).toBeNull();
  expect(confirm).toHaveBeenCalledTimes(3);
  await link("Back to search history");
  await screen.findByText("No saved history yet.");
  expect(calls()).toEqual([["GET", "/api/me"], ["GET", pageOne], ["GET", answerPath],
    ["DELETE", answerPath], ["DELETE", answerPath], ["GET", pageOne]]);
  for (const [, init] of request.mock.calls) {
    expect(init).toMatchObject({ credentials: "same-origin", cache: "no-store" });
    expect(init?.body).toBeUndefined();
  }
});

it("shows an unavailable entry on direct access, even as admin, and after a stale delete", async () => {
  request.mockResolvedValueOnce(identity("admin@example.org", "admin"))
    .mockResolvedValueOnce(failure(404)).mockResolvedValueOnce(list([searchItem]))
    .mockResolvedValueOnce(Response.json({ ...searchItem, response: { results: [] } }))
    .mockResolvedValueOnce(failure(404));
  open(`/history/${answerItem.id}`);
  const unavailable = "This history entry is not available. It may have been deleted.";
  await screen.findByText(unavailable);
  expect(screen.queryByRole("button", { name: "Delete history entry" })).toBeNull();
  await link("Back to search history");
  await link(searchItem.question);
  await screen.findByText("No matching evidence was found in the saved search.");
  await button("Delete history entry");
  await screen.findByText(unavailable);
  expect(screen.queryByRole("heading", { name: searchItem.question })).toBeNull();
  expect(screen.queryByText("History entry deleted.")).toBeNull();
});

it("clears the snapshot when the server denies deletion without signing out", async () => {
  request.mockResolvedValueOnce(identity()).mockResolvedValueOnce(detail()).mockResolvedValueOnce(failure(403));
  open(`/history/${answerItem.id}`);
  await button("Delete history entry");
  await screen.findByText("Access denied. The server did not allow this request.");
  expect(screen.queryByRole("heading", { name: answerItem.question })).toBeNull();
  expect(screen.queryByRole("button", { name: "Delete history entry" })).toBeNull();
  expect(screen.getByRole("button", { name: "Log out" })).toBeTruthy();
});

it("redirects to login when a history request detects session expiry", async () => {
  request.mockResolvedValueOnce(identity()).mockResolvedValueOnce(failure(401));
  open();
  await screen.findByText("Your session expired. Log in again.");
  expect(location.pathname).toBe("/login");
  expect(screen.queryByRole("link", { name: "Search history" })).toBeNull();
  expect(calls()).toEqual([["GET", "/api/me"], ["GET", pageOne]]);
});

it("clears private history on logout and ignores a late snapshot after another user signs in", async () => {
  let respond!: (reply: Response) => void;
  request.mockResolvedValueOnce(identity()).mockResolvedValueOnce(list([answerItem, searchItem]))
    .mockResolvedValueOnce(detail()).mockResolvedValueOnce(list([answerItem, searchItem]))
    .mockReturnValueOnce(new Promise(resolve => { respond = resolve; }))
    .mockResolvedValueOnce(noContent()).mockResolvedValueOnce(identity("another@example.org"))
    .mockResolvedValueOnce(list());
  open();
  await link(answerItem.question);
  await screen.findByRole("heading", { name: document.title });
  await link("Back to search history");
  await link(searchItem.question);
  await screen.findByText("Loading history entry…");
  const previousSignal = request.mock.calls[4][1]?.signal;
  await button("Log out");
  await screen.findByRole("heading", { name: "Log in" });
  expect(previousSignal?.aborted).toBe(true);
  expect(screen.queryByText(answerItem.question)).toBeNull();
  expect(screen.queryByRole("heading", { name: document.title })).toBeNull();

  fireEvent.input(screen.getByLabelText("Email"), { target: { value: "another@example.org" } });
  fireEvent.input(screen.getByLabelText("Password"), { target: { value: "example phrase" } });
  await button("Log in");
  await screen.findByRole("heading", { name: "Evidence search" });
  await link("Search history");
  await screen.findByText("No saved history yet.");
  const late = Response.json({ ...searchItem, response: { results: [searchEvidence] } });
  const decoded = vi.spyOn(late, "json");
  respond(late);
  await vi.waitFor(() => expect(decoded).toHaveBeenCalled());
  await decoded.mock.results[0].value;
  flush();
  expect(screen.getByText("another@example.org")).toBeTruthy();
  expect(screen.queryByText(searchItem.question)).toBeNull();
  expect(screen.queryByRole("heading", { name: document.title })).toBeNull();
  expect(screen.getByText("No saved history yet.")).toBeTruthy();
  expect(localStorage.length).toBe(0);
  expect(sessionStorage.length).toBe(0);
});

it.each(["open", "loading"])("clears a saved entry (%s) when another tab logs out and signs in", async entryState => {
  let resolveEntry!: (reply: Response) => void;
  let resolveLogoutCheck!: (reply: Response) => void;
  const pendingEntry = new Promise<Response>(resolve => { resolveEntry = resolve; });
  const logoutCheck = new Promise<Response>(resolve => { resolveLogoutCheck = resolve; });
  const nextEmail = "another@example.org";
  let clearedBeforeCheck = false;
  request.mockResolvedValueOnce(identity())
    .mockReturnValueOnce(entryState === "open" ? Promise.resolve(detail()) : pendingEntry)
    .mockResolvedValueOnce(identity())
    .mockResolvedValueOnce(noContent())
    .mockImplementationOnce(() => {
      clearedBeforeCheck = request.mock.calls[1][1]?.signal?.aborted === true
        && !screen.queryByText(answerItem.question)
        && !screen.queryByRole("region", { name: "Answer and evidence" })
        && !screen.queryByText("reader@example.org");
      return logoutCheck;
    })
    .mockResolvedValueOnce(identity(nextEmail))
    .mockResolvedValueOnce(identity(nextEmail))
    .mockResolvedValueOnce(failure(404));
  open(`/history/${answerItem.id}`);
  if (entryState === "open") {
    await screen.findByRole("heading", { name: document.title });
    expect(screen.getByRole("region", { name: "Answer and evidence" }).textContent).toContain(answer.answer);
  } else {
    await vi.waitFor(() => expect(request.mock.calls[1]?.[0]).toBe(answerPath));
  }
  const otherTab = createRoot(dispose => ({ dispose, session: createSession() }));
  try {
    await vi.waitFor(() => expect(otherTab.session.identity()?.email).toBe("reader@example.org"));
    await otherTab.session.signOut();
    await screen.findByText(/Checking your session/);
    await vi.waitFor(() => expect(request.mock.calls[4]?.[0]).toBe("/api/me"));
    const logoutCheckSignal = request.mock.calls[4][1]?.signal;
    expect(clearedBeforeCheck).toBe(true);

    await otherTab.session.submit("login", { email: nextEmail, password: "example phrase" });
    await screen.findByText("This history entry is not available. It may have been deleted.");
    expect(logoutCheckSignal?.aborted).toBe(true);
    expect(screen.getByText(nextEmail)).toBeTruthy();
    expect(calls()).toEqual([
      ["GET", "/api/me"], ["GET", answerPath], ["GET", "/api/me"], ["POST", "/api/logout"],
      ["GET", "/api/me"], ["POST", "/api/login"], ["GET", "/api/me"], ["GET", answerPath],
    ]);

    const staleIdentity = identity();
    const decodedIdentity = vi.spyOn(staleIdentity, "json");
    resolveLogoutCheck(staleIdentity);
    const staleEntry = detail();
    const decodedEntry = vi.spyOn(staleEntry, "json");
    resolveEntry(staleEntry);
    await vi.waitFor(() => {
      expect(decodedIdentity).toHaveBeenCalled();
      if (entryState === "loading") expect(decodedEntry).toHaveBeenCalled();
    });
    await decodedIdentity.mock.results[0].value;
    await decodedEntry.mock.results[0]?.value;
    flush();
    expect(screen.getByText(nextEmail)).toBeTruthy();
    expect(screen.queryByText(answerItem.question)).toBeNull();
    expect(screen.queryByRole("region", { name: "Answer and evidence" })).toBeNull();
  } finally {
    otherTab.dispose();
  }
});
