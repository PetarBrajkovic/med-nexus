import { cleanup, fireEvent, render, screen } from "@solidjs/testing-library";
import { flush } from "solid-js";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ImportPage } from "./ImportPage";

const request = vi.fn();
const accepted = () => Response.json({ job_id: 7 }, { status: 202 });
function status(state: string, failed = 0) {
  return Response.json({
    id: 7, status: state, total: 5, indexed: state === "completed" ? 4 - failed : 1,
    skipped: 1, failed,
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", request.mockReset());
  render(() => <ImportPage />);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function tick(ms = 0) {
  await vi.advanceTimersByTimeAsync(ms);
  flush();
}

async function click(name: string) {
  fireEvent.click(screen.getByRole("button", { name }));
  await tick();
}

function fill(label: RegExp, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
  flush();
}

async function query() {
  fill(/PubMed query/, "  diabetes ");
  fill(/Maximum results/, "5");
  await click("Start import");
}

it.each(["completed", "interrupted"])("polls until %s and stops", async terminal => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("running"))
    .mockResolvedValueOnce(status(terminal));
  await query();
  expect(request).toHaveBeenCalledWith("/api/imports/pubmed", expect.objectContaining({
    method: "POST", body: JSON.stringify({ query: "diabetes", max_results: 5 }),
  }));
  expect(screen.getByText("Job 7: running")).toBeTruthy();
  await tick(2999);
  expect(request).toHaveBeenCalledTimes(2);
  await tick(1);
  expect(request).toHaveBeenLastCalledWith("/api/imports/7", expect.anything());
  expect(screen.getByText(`Job 7: ${terminal}`)).toBeTruthy();
  await tick(12000);
  expect(request).toHaveBeenCalledTimes(3);
});

it("stops polling on unmount", async () => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("running"));
  await query();
  cleanup();
  await tick(9000);
  expect(request).toHaveBeenCalledTimes(2);
});

it("shows the completed failure summary and all server counts", async () => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("completed", 2));
  await query();
  expect(screen.getByText("Job 7: completed with 2 failures")).toBeTruthy();
  for (const [label, value] of Object.entries({ Total: 5, Indexed: 2, Failed: 2, Skipped: 1 })) {
    expect(screen.getByText(label).nextElementSibling?.textContent).toBe(String(value));
  }
});

it("posts exact PMIDs, retries an interrupted job and follows it to completion", async () => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("interrupted"))
    .mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("running"))
    .mockResolvedValueOnce(status("completed"));
  fill(/Import by/, "pmids");
  fill(/PMIDs/, "42, 53\n64");
  await click("Start import");
  expect(JSON.parse(request.mock.calls[0][1].body)).toEqual({ pmids: ["42", "53", "64"] });
  await click("Retry");
  expect(request).toHaveBeenNthCalledWith(3, "/api/imports/7/retry", expect.objectContaining({ method: "POST" }));
  expect(screen.getByText("Job 7: running")).toBeTruthy();
  await tick(3000);
  expect(screen.getByText("Job 7: completed")).toBeTruthy();
});

it("requests similar articles without silently dropping expansion on rejection", async () => {
  request.mockResolvedValueOnce(new Response(null, { status: 422 }));
  fill(/Import by/, "pmids");
  fill(/PMIDs/, "42");
  fill(/Similar articles/, "3");
  await click("Start import");
  expect(JSON.parse(request.mock.calls[0][1].body)).toEqual({ pmids: ["42"], similar_per_pmid: 3 });
  expect(screen.getByRole("alert").textContent).toContain("server rejected");
  await tick(9000);
  expect(request).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("Total")).toBeNull();
});

it("pauses on a bad status and checks the same job without another POST", async () => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("running"))
    .mockResolvedValueOnce(Response.json({ id: 7, status: "completed" }))
    .mockResolvedValueOnce(status("completed"));
  await query();
  await tick(9000);
  expect(request).toHaveBeenCalledTimes(3);
  expect(screen.getByRole("alert").textContent).toContain("status is unknown");
  expect(screen.getByText("Indexed").nextElementSibling?.textContent).toBe("1");
  await click("Check status");
  expect(request).toHaveBeenLastCalledWith("/api/imports/7", expect.anything());
  expect(screen.getByText("Job 7: completed")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("can check status after a lost retry response", async () => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(status("interrupted"))
    .mockRejectedValueOnce(new TypeError()).mockResolvedValueOnce(status("completed"));
  await query();
  await click("Retry");
  expect(screen.getByRole("alert").textContent).toContain("confirm retry");
  await click("Check status");
  expect(screen.getByText("Job 7: completed")).toBeTruthy();
});

it("aborts an outstanding read and ignores a late response on unmount", async () => {
  let resolve!: (response: Response) => void;
  const pending = new Promise<Response>(done => { resolve = done; });
  request.mockResolvedValueOnce(accepted()).mockReturnValueOnce(pending);
  await query();
  await tick(9000);
  expect(request).toHaveBeenCalledTimes(2);
  cleanup();
  expect(request.mock.calls[1][1].signal.aborted).toBe(true);
  resolve(status("running"));
  await tick(9000);
  expect(request).toHaveBeenCalledTimes(2);
});

it("does not offer retry when Rust has no resolved PMID list", async () => {
  request.mockResolvedValueOnce(accepted()).mockResolvedValueOnce(Response.json({
    id: 7, status: "interrupted", total: 0, indexed: 0, failed: 0, skipped: 0,
  }));
  await query();
  expect(screen.getByText(/No PMID list was saved/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
});

it("does not poll or invent counters after a failed start", async () => {
  request.mockRejectedValueOnce(new TypeError());
  await query();
  await tick(9000);
  expect(screen.getByRole("alert").textContent).toContain("confirm the import");
  expect(request).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("Total")).toBeNull();
});
