import { cleanup, fireEvent, render, screen, within } from "@solidjs/testing-library";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";

const request = vi.fn<typeof fetch>();
const pageOne = "/api/audit?page=1&page_size=20";
const pageTwo = "/api/audit?page=2&page_size=20";
const historyDeleted = {
  id: "42", action: "history_deleted", actor_user_id: "9007199254740993",
  target_type: "search_history", target_id: "7", created_at: "2026-07-01T12:00:00Z",
};
const loginFailed = {
  id: "41", action: "login_failed", actor_user_id: null,
  target_type: null, target_id: null, created_at: "2026-07-01T11:59:00Z",
};
const documentDeleted = {
  id: "40", action: "document_deleted", actor_user_id: "3", target_type: "document",
  target_id: "fbd94c90-5ca0-4cd2-807f-e65603ee37a2", created_at: "2026-07-01T11:58:00Z",
};
const identity = (role = "admin") => Response.json({ role, email: "operator@example.org" });
const list = (items: object[] = [], has_more = false) => Response.json({ items, has_more });
const failure = (status: number) => Response.json({
  error: { code: "failed", message: "Private server details" },
}, { status });
const calls = () => request.mock.calls.map(([path, init]) => [init?.method ?? "GET", path]);

beforeEach(() => {
  vi.stubGlobal("fetch", request.mockReset());
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function open(path = "/audit") {
  history.replaceState(null, "", path);
  render(() => <App />);
}

async function button(name: string) {
  fireEvent.click(await screen.findByRole("button", { name }));
}

it("opens the read-only log from admin navigation and pages without exposing sensitive fields", async () => {
  const loginWithExtras = {
    ...loginFailed, email: "private@example.org", details: { reason: "private failure reason" },
    query: "private clinical question",
  };
  request.mockResolvedValueOnce(identity()).mockResolvedValueOnce(list([historyDeleted, loginWithExtras], true))
    .mockResolvedValueOnce(list([documentDeleted])).mockResolvedValueOnce(list([historyDeleted, loginWithExtras], true));
  open("/upload");
  const link = await screen.findByRole("link", { name: "Audit log" });
  expect(link.getAttribute("href")).toBe("/audit");
  fireEvent.click(link, { button: 0 });
  const events = await screen.findByRole("list", { name: "Audit events" });
  const [newest, older] = within(events).getAllByRole("listitem");
  expect(within(newest).getByRole("heading").textContent).toBe("history_deleted");
  expect(within(newest).getByText("Actor ID: 9007199254740993")).toBeTruthy();
  expect(within(newest).getByText("Target type: search_history")).toBeTruthy();
  expect(within(newest).getByText("Target ID: 7")).toBeTruthy();
  expect(newest.querySelector("time")?.getAttribute("datetime")).toBe(historyDeleted.created_at);
  expect(within(newest).getByText(historyDeleted.created_at)).toBeTruthy();
  expect(within(older).getByRole("heading").textContent).toBe("login_failed");
  expect(older.textContent).toMatch(/Actor ID: —.*Target type: —.*Target ID: —/s);
  const main = screen.getByRole("main");
  expect(main.textContent).not.toMatch(/email|private|details|query/i);
  expect(within(main).getAllByRole("button").map(control => control.textContent)).toEqual(["Next"]);

  await button("Next");
  await screen.findByText(`Target ID: ${documentDeleted.target_id}`);
  expect(screen.queryByText("history_deleted")).toBeNull();
  expect(screen.getByText("Page 2")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Next" })).toBeNull();
  await button("Previous");
  await screen.findByText("history_deleted");
  expect(screen.getByText("Page 1")).toBeTruthy();
  expect(calls()).toEqual([["GET", "/api/me"], ["GET", pageOne], ["GET", pageTwo], ["GET", pageOne]]);
  for (const [, init] of request.mock.calls.slice(1)) {
    expect(init).toMatchObject({ cache: "no-store", credentials: "same-origin" });
    expect(init?.body).toBeUndefined();
  }
});

it("reports an empty log without offering another page", async () => {
  request.mockResolvedValueOnce(identity()).mockResolvedValueOnce(list());
  open();
  await screen.findByText("No audit events yet.");
  expect(screen.queryByRole("list", { name: "Audit events" })).toBeNull();
  expect(within(screen.getByRole("main")).queryByRole("button")).toBeNull();
});

it("clears the previous page on a failed read and retries the same page", async () => {
  request.mockResolvedValueOnce(identity()).mockResolvedValueOnce(list([historyDeleted], true))
    .mockResolvedValueOnce(failure(400)).mockRejectedValueOnce(new TypeError("Connection failed"))
    .mockResolvedValueOnce(list([loginFailed]));
  open();
  await screen.findByText("history_deleted");
  await button("Next");
  expect((await screen.findByRole("alert")).textContent).toBe("Could not load the audit log. Try again.");
  expect(screen.queryByText("history_deleted")).toBeNull();
  await button("Retry audit log");
  await screen.findByRole("alert");
  await button("Retry audit log");
  await screen.findByText("login_failed");
  expect(screen.queryByRole("alert")).toBeNull();
  expect(calls()).toEqual([["GET", "/api/me"], ["GET", pageOne],
    ["GET", pageTwo], ["GET", pageTwo], ["GET", pageTwo]]);
});

it.each(["user", "anonymous"])("blocks direct navigation for %s without fetching audit events", async role => {
  request.mockResolvedValueOnce(role === "user" ? identity(role) : failure(401));
  open();
  await screen.findByRole("heading", { name: role === "user" ? "Access denied" : "Log in" });
  expect(screen.queryByRole("link", { name: "Audit log" })).toBeNull();
  expect(calls()).toEqual([["GET", "/api/me"]]);
});

it("clears audit results and navigation on 403 without logging out", async () => {
  request.mockResolvedValueOnce(identity()).mockResolvedValueOnce(list([historyDeleted], true))
    .mockResolvedValueOnce(failure(403));
  open();
  await screen.findByText("history_deleted");
  await button("Next");
  await screen.findByRole("heading", { name: "Access denied" });
  expect(screen.queryByRole("list", { name: "Audit events" })).toBeNull();
  expect(screen.queryByText("history_deleted")).toBeNull();
  expect(screen.queryByRole("link", { name: "Audit log" })).toBeNull();
  expect(screen.queryByText("Private server details")).toBeNull();
  expect(screen.getByRole("button", { name: "Log out" })).toBeTruthy();
  expect(calls()).toEqual([["GET", "/api/me"], ["GET", pageOne], ["GET", pageTwo]]);
});

it("redirects to login when the audit endpoint returns 401", async () => {
  request.mockResolvedValueOnce(identity()).mockResolvedValueOnce(failure(401));
  open();
  await screen.findByText("Your session expired. Log in again.");
  expect(location.pathname).toBe("/login");
  expect(screen.queryByRole("link", { name: "Audit log" })).toBeNull();
  expect(calls()).toEqual([["GET", "/api/me"], ["GET", pageOne]]);
});

it("clears the visible log and discards its page on logout", async () => {
  request.mockResolvedValueOnce(identity()).mockResolvedValueOnce(list([historyDeleted], true))
    .mockResolvedValueOnce(list([loginFailed])).mockResolvedValueOnce(new Response(null, { status: 204 }));
  open();
  await screen.findByText("history_deleted");
  await button("Next");
  await screen.findByText("login_failed");
  await button("Log out");
  await screen.findByRole("heading", { name: "Log in" });
  expect(screen.queryByRole("link", { name: "Audit log" })).toBeNull();
  expect(screen.queryByRole("list", { name: "Audit events" })).toBeNull();
  expect(screen.queryByText("Page 2")).toBeNull();
  expect(request.mock.calls[2][1]?.signal?.aborted).toBe(true);
  expect(calls()).toEqual([["GET", "/api/me"], ["GET", pageOne], ["GET", pageTwo], ["POST", "/api/logout"]]);
});
