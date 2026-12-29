import { cleanup, fireEvent, render, screen } from "@solidjs/testing-library";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";

const request = vi.fn<typeof fetch>();
const credentials = { email: "reader@example.org", password: "example phrase" };

function identity(role: "user" | "admin" = "user") {
  return Response.json({ email: credentials.email, role });
}

function failure(status: number, code: string) {
  return Response.json({ error: { code, message: "Server error details" } }, { status });
}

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

function open(path: string) {
  history.replaceState(null, "", path);
  render(() => <App />);
}

function follow(name: string) {
  fireEvent.click(screen.getByRole("link", { name }), { button: 0 });
  return screen.findByRole("heading", { name });
}

function submitCredentials(action: string) {
  fireEvent.input(screen.getByLabelText("Email"), { target: { value: credentials.email } });
  fireEvent.input(screen.getByLabelText("Password"), { target: { value: credentials.password } });
  fireEvent.click(screen.getByRole("button", { name: action }));
}

function submitSearch(question: string) {
  fireEvent.input(screen.getByRole("searchbox", { name: "Question" }), { target: { value: question } });
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
}

it("registers without signing in, then logs in with the server identity", async () => {
  request.mockResolvedValueOnce(failure(401, "unauthorized"))
    .mockResolvedValueOnce(failure(409, "email_taken"))
    .mockResolvedValueOnce(new Response(null, { status: 201 }))
    .mockResolvedValueOnce(failure(401, "invalid_credentials"))
    .mockResolvedValueOnce(identity());
  open("/search");
  await screen.findByRole("heading", { name: "Log in" });
  expect(location.pathname).toBe("/login");
  expect(screen.queryByRole("button", { name: "Search" })).toBeNull();
  await follow("Create account");

  submitCredentials("Create account");
  await screen.findByText("An account with this email already exists.");
  submitCredentials("Create account");
  await screen.findByText("Account created. Log in to continue.");
  expect(location.pathname).toBe("/login");
  expect(screen.queryByRole("button", { name: "Log out" })).toBeNull();
  expect(screen.getByLabelText<HTMLInputElement>("Password").value).toBe("");

  submitCredentials("Log in");
  await screen.findByText("Wrong email or password");
  expect(location.pathname).toBe("/login");
  submitCredentials("Log in");
  await screen.findByRole("heading", { name: "Evidence search" });
  expect(screen.getByText(credentials.email)).toBeTruthy();
  expect(screen.queryByRole("link", { name: "PubMed import" })).toBeNull();
  expect(request.mock.calls.map(([path]) => path)).toEqual([
    "/api/me", "/api/register", "/api/register", "/api/login", "/api/login",
  ]);
  for (const [, init] of request.mock.calls.slice(1)) {
    expect(init).toMatchObject({
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(credentials),
    });
    expect([...new Headers(init?.headers).keys()]).toEqual(["content-type"]);
  }
  expect(localStorage.length).toBe(0);
  expect(sessionStorage.length).toBe(0);
});

it.each(["user", "admin"] as const)("restores %s navigation from /api/me on page load and refresh", async role => {
  request.mockImplementation(async () => identity(role));
  open("/upload");
  await screen.findByRole("button", { name: "Upload PDF" });
  await follow("Ask a question");
  expect(screen.getByRole("button", { name: "Get answer" })).toBeTruthy();
  expect(Boolean(screen.queryByRole("link", { name: "PubMed import" }))).toBe(role === "admin");
  if (role === "admin") {
    await follow("PubMed import");
    expect(screen.getByRole("button", { name: "Start import" })).toBeTruthy();
  }
  expect(request.mock.calls.map(([path]) => path)).toEqual(["/api/me"]);

  cleanup();
  open("/import");
  await screen.findByRole("heading", { name: role === "admin" ? "PubMed import" : "Access denied" });
  expect(Boolean(screen.queryByRole("button", { name: "Start import" }))).toBe(role === "admin");
  expect(request.mock.calls.map(([path]) => path)).toEqual(["/api/me", "/api/me"]);
  for (const [, init] of request.mock.calls) {
    expect(init?.method ?? "GET").toBe("GET");
    expect(init).toMatchObject({ credentials: "same-origin", cache: "no-store" });
  }
});

it("shows a server 403 without signing out an admin", async () => {
  request.mockResolvedValueOnce(identity("admin"))
    .mockResolvedValueOnce(failure(403, "forbidden"));
  open("/import");
  await screen.findByRole("heading", { name: "PubMed import" });
  fireEvent.input(screen.getByLabelText("PubMed query"), { target: { value: "clinical trials" } });
  fireEvent.click(screen.getByRole("button", { name: "Start import" }));
  expect((await screen.findByRole("alert")).textContent).toMatch(/Access denied/);
  expect(location.pathname).toBe("/import");
  expect(screen.getByRole("button", { name: "Log out" })).toBeTruthy();
  expect(request.mock.calls.map(([path]) => path)).toEqual(["/api/me", "/api/imports/pubmed"]);
});

it("clears the protected page and redirects once when a request detects expiry", async () => {
  request.mockResolvedValueOnce(identity())
    .mockResolvedValueOnce(failure(401, "unauthorized"));
  open("/search");
  await screen.findByRole("heading", { name: "Evidence search" });
  submitSearch("A question from the expired session");
  await screen.findByText("Your session expired. Log in again.");
  expect(location.pathname).toBe("/login");
  expect(screen.queryByRole("searchbox")).toBeNull();
  expect(screen.queryByText(credentials.email)).toBeNull();
  expect(request.mock.calls.map(([path]) => path)).toEqual(["/api/me", "/api/search"]);
});

it("logs out with a bodyless POST, aborts a private request, and reopens the page empty on login", async () => {
  request.mockResolvedValueOnce(identity())
    .mockReturnValueOnce(new Promise<Response>(() => {}))
    .mockResolvedValueOnce(new Response(null, { status: 204 }))
    .mockResolvedValueOnce(identity());
  open("/search");
  await screen.findByRole("heading", { name: "Evidence search" });
  submitSearch("Previous session draft");
  fireEvent.click(screen.getByRole("button", { name: "Log out" }));
  await screen.findByRole("heading", { name: "Log in" });
  expect(request.mock.calls[1][1]?.signal?.aborted).toBe(true);
  expect(request.mock.calls[2]).toEqual(["/api/logout", expect.objectContaining({
    method: "POST", credentials: "same-origin",
  })]);
  expect(request.mock.calls[2][1]?.body).toBeUndefined();
  expect(request.mock.calls[2][1]?.headers).toBeUndefined();
  expect(screen.queryByRole("searchbox")).toBeNull();
  expect(screen.queryByText(credentials.email)).toBeNull();

  submitCredentials("Log in");
  const search = await screen.findByRole<HTMLInputElement>("searchbox");
  expect(search.value).toBe("");
  expect(request).toHaveBeenCalledTimes(4);
});
