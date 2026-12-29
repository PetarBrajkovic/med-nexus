import { cleanup, fireEvent, render, screen } from "@solidjs/testing-library";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "./App";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function stubHealth(request: typeof fetch) {
  vi.stubGlobal("fetch", (url: string, init: RequestInit) => url === "/api/me"
    ? Promise.resolve(new Response(null, { status: 401 }))
    : request(url, init));
}

function health(db: boolean, ai: boolean) {
  return Response.json({ status: "ok", db, ai });
}

function status(service: string) {
  return screen.getByText(service).nextElementSibling?.textContent;
}

it("checks all services on load and replaces the results on refresh", async () => {
  const request = vi.fn()
    .mockResolvedValueOnce(health(true, true))
    .mockRejectedValueOnce(new TypeError())
    .mockResolvedValueOnce(health(true, false));
  stubHealth(request);
  render(() => <App />);
  expect(screen.getByRole("link", { name: "Service status" }).getAttribute("href")).toBe("/");
  expect(screen.queryByRole("link", { name: "PubMed import" })).toBeNull();
  expect(screen.getAllByText("Checking…")).toHaveLength(3);
  expect(await screen.findByRole("link", { name: "Log in" })).toBeTruthy();
  expect(await screen.findAllByText("Reachable")).toHaveLength(3);
  expect(request).toHaveBeenCalledWith("/api/health", expect.anything());
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  await screen.findByText("Check failed");
  expect(request).toHaveBeenCalledTimes(2);
  expect(status("MySQL database")).toBe("Unknown");
  expect(status("Python AI service")).toBe("Unknown");
  expect(screen.getByText(/decision support, not diagnosis/)).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  await screen.findByText("Unavailable");
  expect(status("Rust API")).toBe("Reachable");
  expect(screen.queryByText(/Could not verify/)).toBeNull();
});

it.each([[true, false], [false, true], [false, false]])(
  "reports independent dependency flags: db=%s ai=%s", async (db, ai) => {
    stubHealth(vi.fn().mockResolvedValue(health(db, ai)));
    render(() => <App />);
    await screen.findAllByText("Unavailable");
    expect(status("Rust API")).toBe("Reachable");
    expect(status("MySQL database")).toBe(db ? "Reachable" : "Unavailable");
    expect(status("Python AI service")).toBe(ai ? "Reachable" : "Unavailable");
    expect(screen.getByText(/does not test retrieval/)).toBeTruthy();
  },
);

it.each([new Response(null, { status: 503 }), Response.json({ status: "ok", db: true })])(
  "rejects an HTTP error or incomplete response ($status)", async (response) => {
    stubHealth(vi.fn().mockResolvedValue(response));
    render(() => <App />);
    await screen.findByText("Check failed");
    expect(screen.getAllByText("Unknown")).toHaveLength(2);
  },
);
