import { cleanup, fireEvent, render, screen, within } from "@solidjs/testing-library";
import { createSignal, flush } from "solid-js";
import { afterEach, expect, it } from "vitest";
import { AnswerPanel } from "./AnswerPanel";
import type { AnswerChunk, AnswerPanelState, AnswerResponse } from "./answer";

const original: AnswerChunk = {
  document_id: "6f1c2a9e-4702-4a8f-a650-a61b84d36d5b",
  chunk_index: 3,
  text: "  Sleep was recorded daily.\n\n<em>Original text</em>.",
  page: null,
  section: "Abstract",
  score: 0.87,
};
const pdf: AnswerChunk = {
  ...original,
  document_id: "b3ef6774-67b6-4db7-99e6-11c4ea757242",
  text: "The protocol included an interview.",
  section: null,
  page: 2,
  score: 0,
};
const answer: AnswerResponse = {
  abstained: false,
  answer: "The trial measured sleep [1][2]. Sleep was recorded daily [1].",
  key_findings: [{ text: "Daily sleep records", citations: [1] }],
  citations: [
    {
      marker: 2, document_id: pdf.document_id, chunk_index: pdf.chunk_index,
      title: "Uploaded protocol", pmid: null, url: null,
    },
    {
      marker: 1, document_id: original.document_id, chunk_index: original.chunk_index,
      title: "Example trial", pmid: "123", url: "https://pubmed.ncbi.nlm.nih.gov/123/",
    },
  ],
  chunks: [{ ...original, chunk_index: 0, text: "Another chunk from the trial." }, pdf, original],
};

function showPanel(initial: AnswerPanelState) {
  const [state, setState] = createSignal(initial);
  render(() => <AnswerPanel state={state()} />);
  return (next: AnswerPanelState) => {
    setState(next);
    flush();
  };
}

afterEach(cleanup);

it("links inline and finding markers to focusable original evidence by document and chunk index", () => {
  showPanel({ kind: "result", response: answer });
  const trial = screen.getByRole("heading", { name: "Example trial" });
  const protocol = screen.getByRole("heading", { name: "Uploaded protocol" });
  const references = screen.getAllByRole<HTMLAnchorElement>("link", { name: "View evidence 1" });
  expect(references).toHaveLength(3);
  expect(references[2].parentElement?.textContent).toBe("Daily sleep records [1]");
  for (const reference of references) {
    expect(reference.getAttribute("href")).toBe(`#${trial.id}`);
    expect(reference.tabIndex).toBe(0);
    reference.focus();
    expect(document.activeElement).toBe(reference);
    fireEvent.click(reference);
    expect(document.activeElement).toBe(trial);
  }
  const second = screen.getByRole("link", { name: "View evidence 2" });
  expect(second.getAttribute("href")).toBe(`#${protocol.id}`);
  fireEvent.click(second);
  expect(document.activeElement).toBe(protocol);

  const cited = trial.closest("li")!;
  expect(cited.querySelector("blockquote")?.textContent).toBe(original.text);
  expect(cited.querySelector("em")).toBeNull();
  expect(within(cited).getByText("Section: Abstract")).toBeTruthy();
  expect(within(cited).getByText("Score: 0.87")).toBeTruthy();
  expect(within(cited).getByRole("link", { name: "PMID 123" }).getAttribute("href"))
    .toBe("https://pubmed.ncbi.nlm.nih.gov/123/");

  const uploaded = within(protocol.closest("li")!);
  expect(uploaded.getByText("Page: 2")).toBeTruthy();
  expect(uploaded.getByText("Score: 0")).toBeTruthy();
  expect(uploaded.queryByRole("link")).toBeNull();
  expect(uploaded.queryByText(/Section:|PMID/)).toBeNull();
});

it("renders the PubMed source link without URL.parse", () => {
  const parse = Object.getOwnPropertyDescriptor(URL, "parse");
  Object.defineProperty(URL, "parse", { configurable: true, value: undefined });
  try {
    showPanel({ kind: "result", response: answer });
    expect(screen.getByRole("link", { name: "PMID 123" }).getAttribute("href"))
      .toBe("https://pubmed.ncbi.nlm.nih.gov/123/");
  } finally {
    if (parse) Object.defineProperty(URL, "parse", parse);
    else Reflect.deleteProperty(URL, "parse");
  }
});

it.each([null, "https://", "javascript:alert(1)"])("shows a PMID without a source link for URL %s", url => {
  showPanel({ kind: "result", response: {
    ...answer, citations: [{ ...answer.citations[1], url }],
  } });
  expect(screen.getByText("PMID 123")).toBeTruthy();
  expect(screen.queryByRole("link", { name: "PMID 123" })).toBeNull();
  expect(screen.queryByRole("link", { name: "View evidence 2" })).toBeNull();
  expect(screen.getByText(/The trial measured sleep/).textContent).toBe(answer.answer);
});

it.each(["http://example.org/protocol.pdf", "https://example.org/protocol.pdf"])(
  "shows the source link %s without requiring a PMID", url => {
    showPanel({ kind: "result", response: {
      ...answer, citations: [{ ...answer.citations[0], url }],
    } });
    expect(screen.getByRole("link", { name: "View source" }).getAttribute("href")).toBe(url);
  },
);

it("clears stale answers, keeps the disclaimer, and distinguishes abstention from failure", () => {
  const update = showPanel({ kind: "idle" });
  const disclaimer = screen.getByText("Clinical decision support, not diagnosis.");
  update({ kind: "result", response: answer });
  expect(screen.getByRole("heading", { name: "Answer" })).toBeTruthy();

  update({ kind: "loading" });
  expect(screen.getByRole("status").textContent).toMatch(/Finding evidence/);
  expect(screen.queryByRole("heading", { name: "Answer" })).toBeNull();
  expect(screen.queryByText("Daily sleep records")).toBeNull();
  expect(screen.queryByRole("heading", { name: "Original evidence" })).toBeNull();

  const abstention: AnswerResponse = {
    abstained: true, reason: "insufficient_evidence", answer: null, key_findings: [], citations: [],
    chunks: [{ ...original, text: "Weak original evidence.", score: 0.12 }],
  };
  update({ kind: "result", response: abstention });
  expect(screen.getByRole("status").textContent).toMatch(/Insufficient evidence/);
  expect(screen.getByRole("alert").textContent).toBe("");
  const weakEvidence = within(screen.getByRole("region", { name: "Low-scoring evidence" }));
  expect(weakEvidence.getByText("Weak original evidence.")).toBeTruthy();
  expect(weakEvidence.getByText("Score: 0.12")).toBeTruthy();
  expect(weakEvidence.queryByRole("link")).toBeNull();

  update({ kind: "result", response: { ...abstention, chunks: [] } });
  expect(screen.getByRole("status").textContent).toMatch(/Insufficient evidence/);
  expect(screen.queryByRole("region", { name: "Low-scoring evidence" })).toBeNull();

  update({ kind: "error", message: "The AI service is not responding." });
  expect(screen.getByRole("status").textContent).toBe("");
  expect(screen.getByRole("alert").textContent).toBe("The AI service is not responding.");
  expect(screen.queryByRole("list")).toBeNull();
  expect(screen.getByText("Clinical decision support, not diagnosis.")).toBe(disclaimer);
});
