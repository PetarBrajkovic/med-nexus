import { cleanup, fireEvent, render, screen } from "@solidjs/testing-library";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "./App";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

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
  vi.stubGlobal("fetch", request);
  render(() => <App />);
  expect(screen.getByRole("link", { name: "Service status" }).getAttribute("href")).toBe("/");
  expect(screen.getByRole("link", { name: "PubMed import" }).getAttribute("href")).toBe("/import");
  expect(screen.getAllByText("Checking…")).toHaveLength(3);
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
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(health(db, ai)));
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
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response));
    render(() => <App />);
    await screen.findByText("Check failed");
    expect(screen.getAllByText("Unknown")).toHaveLength(2);
  },
);

it("serves the import form directly at /import without a health request", () => {
  const request = vi.fn();
  vi.stubGlobal("fetch", request);
  history.replaceState(null, "", "/import");
  try {
    render(() => <App />);
    expect(screen.getByRole("heading", { name: "PubMed import" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Start import" })).toBeTruthy();
    expect(request).not.toHaveBeenCalled();
  } finally {
    history.replaceState(null, "", "/");
  }
});

it("serves the PDF upload form directly at /upload without a health request", () => {
  const request = vi.fn();
  vi.stubGlobal("fetch", request);
  history.replaceState(null, "", "/upload");
  try {
    render(() => <App />);
    expect(screen.getByRole("heading", { name: "PDF upload" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Upload PDF" })).toBeTruthy();
    expect(request).not.toHaveBeenCalled();
  } finally {
    history.replaceState(null, "", "/");
  }
});
