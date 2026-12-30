import { cleanup, fireEvent, render, screen, within } from "@solidjs/testing-library";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";

const request = vi.fn<typeof fetch>();
const confirmTarget = vi.fn<typeof window.confirm>();
const email = "reader@example.org";
const readerId = "9007199254740993";
const pdfId = "fbd94c90-5ca0-4cd2-807f-e65603ee37a2";
const pdf = { id: pdfId, title: "Study", source: "pdf" };
const article = { id: "212582fa-c3c4-4d04-a7f2-ccfc0cc1e67c", title: "Study", source: "pubmed" };
const pdfTarget = `${pdf.title} (${pdfId})`;
const promotePath = `/api/admin/users/${readerId}/promote`;
const deletePath = `/api/admin/documents/${pdfId}`;

const identity = (role = "admin") => Response.json({ email: "operator@example.org", role });
const users = (role = "user") => Response.json({ users: [{ id: readerId, email, role }] });
const documents = (withPdf = true) => Response.json({ documents: withPdf ? [pdf, article] : [article] });
const noContent = () => new Response(null, { status: 204 });
const failure = (status: number, code: string) => Response.json({
  error: { code, message: "Server error details" },
}, { status });

beforeEach(() => {
  vi.stubGlobal("fetch", request.mockReset());
  vi.spyOn(window, "confirm").mockImplementation(confirmTarget.mockReset().mockReturnValue(true));
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function open(path = "/admin") {
  history.replaceState(null, "", path);
  render(() => <App />);
}

function listing() {
  request.mockResolvedValueOnce(identity()).mockResolvedValueOnce(users()).mockResolvedValueOnce(documents());
}

const calls = () => request.mock.calls.map(([path, options]) => [options?.method ?? "GET", path]);
const lists = [["GET", "/api/me"], ["GET", "/api/admin/users"], ["GET", "/api/admin/documents"]];

async function click(name: string, target?: string) {
  const row = target ? (await screen.findByRole("heading", { name: target })).closest("li")! : undefined;
  fireEvent.click(await (row ? within(row) : screen).findByRole("button", { name }));
}

it("opens from admin navigation, promotes a reader and deletes only the confirmed PDF", async () => {
  let acknowledge!: (response: Response) => void;
  listing();
  request.mockReturnValueOnce(new Promise(resolve => { acknowledge = resolve; }))
    .mockResolvedValueOnce(users("admin")).mockResolvedValueOnce(noContent()).mockResolvedValueOnce(documents(false));
  open("/upload");
  fireEvent.click(await screen.findByRole("link", { name: "Administration" }), { button: 0 });
  await screen.findByRole("heading", { name: "Administration" });
  await screen.findByText("Role: user");
  await click("Promote to admin", email);
  expect(confirmTarget).toHaveBeenNthCalledWith(1, `Promote ${email} to admin?`);
  expect(calls()).toEqual([...lists, ["POST", promotePath]]);
  expect(screen.queryByText(/is now an admin/)).toBeNull();
  acknowledge(noContent());
  await screen.findByText("Role: admin");
  expect(screen.queryByRole("button", { name: "Promote to admin" })).toBeNull();

  await click("Delete document", pdfTarget);
  await screen.findByText(`${pdfTarget} is no longer in the shared knowledge base.`);
  const documentList = within(screen.getByRole("region", { name: "Documents" }));
  await documentList.findByText("Source: PubMed");
  expect(documentList.queryByText("Source: PDF")).toBeNull();
  expect(confirmTarget).toHaveBeenNthCalledWith(2, `Delete ${pdfTarget} from the shared knowledge base?`);
  expect(calls()).toEqual([...lists, ["POST", promotePath], ["GET", "/api/admin/users"],
    ["DELETE", deletePath], ["GET", "/api/admin/documents"]]);
  for (const [, init] of request.mock.calls) {
    expect(init).toMatchObject({ credentials: "same-origin", cache: "no-store" });
    expect(init?.body).toBeUndefined();
    expect(init?.headers).toBeUndefined();
  }
});

it("cancels both actions without writing or reloading", async () => {
  listing();
  confirmTarget.mockReturnValue(false);
  open();
  await click("Promote to admin", email);
  await click("Delete document", pdfTarget);
  expect(confirmTarget).toHaveBeenCalledTimes(2);
  expect(calls()).toEqual(lists);
  expect(screen.getByText("Role: user")).toBeTruthy();
  expect(screen.getByText("Source: PDF")).toBeTruthy();
});

it("reports a stale user and only reloads on explicit request", async () => {
  listing();
  request.mockResolvedValueOnce(failure(404, "not_found"))
    .mockResolvedValueOnce(Response.json({ users: [] }));
  open();
  await click("Promote to admin", email);
  expect((await screen.findByRole("alert")).textContent).toContain(`${email} was not found`);
  expect(screen.queryByText(/is now an admin/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Promote to admin" })).toBeNull();
  expect(calls()).toEqual([...lists, ["POST", promotePath]]);
  await click("Reload users");
  await screen.findByText("No users.");
  expect(calls().at(-1)).toEqual(["GET", "/api/admin/users"]);
});

it("keeps the PDF available for a confirmed retry after a busy job or partial failure", async () => {
  listing();
  request.mockResolvedValueOnce(failure(409, "job_running"))
    .mockResolvedValueOnce(failure(502, "ai_unavailable"))
    .mockResolvedValueOnce(noContent()).mockResolvedValueOnce(documents(false));
  open();
  await click("Delete document", pdfTarget);
  expect((await screen.findByRole("alert")).textContent).toMatch(/after the job finishes/);
  expect(calls()).toEqual([...lists, ["DELETE", deletePath]]);
  await click("Retry deletion", pdfTarget);
  await screen.findByText(/Cleanup may be incomplete/);
  expect(screen.getByText("Source: PDF")).toBeTruthy();
  expect(screen.queryByText(/no longer in the shared knowledge base/)).toBeNull();
  expect(calls()).toEqual([...lists, ["DELETE", deletePath], ["DELETE", deletePath]]);
  await click("Retry deletion", pdfTarget);
  await screen.findByText(`${pdfTarget} is no longer in the shared knowledge base.`);
  await screen.findByRole("heading", { name: `${article.title} (${article.id})` });
  expect(screen.queryByText("Source: PDF")).toBeNull();
  expect(calls().slice(5)).toEqual([["DELETE", deletePath], ["GET", "/api/admin/documents"]]);
  expect(confirmTarget.mock.calls).toEqual(Array.from({ length: 3 }, () => [
    `Delete ${pdfTarget} from the shared knowledge base?`,
  ]));
});

it("distinguishes an acknowledged deletion from a failed reload and retries only the read", async () => {
  listing();
  request.mockResolvedValueOnce(noContent()).mockResolvedValueOnce(failure(500, "storage"))
    .mockResolvedValueOnce(documents(false));
  open();
  await click("Delete document", pdfTarget);
  await screen.findByText(`${pdfTarget} is no longer in the shared knowledge base.`);
  expect((await screen.findByRole("alert")).textContent).toBe("Could not load documents.");
  expect(screen.queryByRole("button", { name: "Retry deletion" })).toBeNull();
  await click("Reload documents");
  await screen.findByText("Source: PubMed");
  expect(screen.queryByRole("alert")).toBeNull();
  expect(calls().slice(3)).toEqual([["DELETE", deletePath],
    ["GET", "/api/admin/documents"], ["GET", "/api/admin/documents"]]);
});

it("hides navigation and refuses direct access for a reader", async () => {
  request.mockResolvedValueOnce(identity("user"));
  open();
  await screen.findByRole("heading", { name: "Access denied" });
  expect(screen.queryByRole("link", { name: "Administration" })).toBeNull();
  expect(calls()).toEqual([["GET", "/api/me"]]);
});

it("removes both lists when the server denies a write, without signing out", async () => {
  listing();
  request.mockResolvedValueOnce(failure(403, "forbidden"));
  open();
  await click("Delete document", pdfTarget);
  expect((await screen.findByRole("alert")).textContent).toMatch(/Access denied/);
  expect(screen.queryByRole("region", { name: "Documents" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Users" })).toBeNull();
  expect(screen.queryByText(/no longer in the shared knowledge base/)).toBeNull();
  expect(screen.getByRole("button", { name: "Log out" })).toBeTruthy();
  expect(calls()).toEqual([...lists, ["DELETE", deletePath]]);
});

it("sends an expired session to login without showing admin data", async () => {
  request.mockResolvedValueOnce(identity()).mockResolvedValueOnce(failure(401, "unauthorized"))
    .mockResolvedValueOnce(documents());
  open();
  await screen.findByText("Your session expired. Log in again.");
  expect(location.pathname).toBe("/login");
  expect(screen.queryByRole("heading", { name: "Administration" })).toBeNull();
  expect(screen.queryByText("Source: PDF")).toBeNull();
  expect(calls()).toEqual(lists);
});
