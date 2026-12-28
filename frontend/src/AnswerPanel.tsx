import { createUniqueId, Show } from "solid-js";
import type { AnswerChunk, AnswerCitation, AnswerPanelState, AnswerResponse } from "./answer";
import "./answer-panel.css";

function chunkKey(chunk: Pick<AnswerChunk, "document_id" | "chunk_index">) {
  return JSON.stringify([chunk.document_id, chunk.chunk_index]);
}

function sourceUrl(url: string | null | undefined) {
  if (!url) return undefined;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : undefined;
  } catch {
    return undefined;
  }
}

function AnswerResult(props: { response: AnswerResponse; id: string }) {
  const { response, id } = props;
  const sources = new Map<string, AnswerCitation>();
  const targets = new Map<number, string>();
  const evidence = response.chunks.map((chunk, index) => ({ chunk, id: `${id}-chunk-${index + 1}` }));
  const targetIds = new Map(evidence.map(item => [chunkKey(item.chunk), item.id]));
  for (const citation of response.citations) {
    const key = chunkKey(citation);
    const target = targetIds.get(key);
    if (target) {
      sources.set(key, citation);
      targets.set(citation.marker, target);
    }
  }

  function reference(marker: number, label = `[${marker}]`) {
    const target = targets.get(marker);
    if (!target) return label;
    return (
      <a href={`#${target}`} aria-label={`View evidence ${marker}`} onClick={event => {
        event.preventDefault();
        document.getElementById(target)?.focus();
      }}>{label}</a>
    );
  }

  return (
    <>
      {!response.abstained && (
        <>
          <h2>Answer</h2>
          <p class="answer-text">{response.answer.split(/(\[\d+\])/).map((part, index) =>
            index % 2 === 0 ? part : reference(Number(part.slice(1, -1)), part)
          )}</p>
          {response.key_findings.length > 0 && (
            <>
              <h3>Key findings</h3>
              <ul>{response.key_findings.map(finding => (
                <li>{finding.text}{finding.citations.map(marker => <> {reference(marker)}</>)}</li>
              ))}</ul>
            </>
          )}
        </>
      )}
      {evidence.length > 0 && (
        <section aria-labelledby={`${id}-evidence`}>
          <h2 id={`${id}-evidence`}>{response.abstained ? "Low-scoring evidence" : "Original evidence"}</h2>
          <ul class="evidence-list">
            {evidence.map((item, index) => {
              const { chunk } = item;
              const source = sources.get(chunkKey(chunk));
              const url = sourceUrl(source?.url);
              return (
                <li>
                  <h3 id={item.id} tabindex={-1}>{source?.title ?? `Evidence passage ${index + 1}`}</h3>
                  {url ? <p><a href={url}>{source?.pmid ? `PMID ${source.pmid}` : "View source"}</a></p>
                    : source?.pmid && <p>PMID {source.pmid}</p>}
                  {chunk.section && <p>Section: {chunk.section}</p>}
                  {chunk.page !== null && <p>Page: {chunk.page}</p>}
                  <p>Score: {chunk.score}</p>
                  <blockquote>{chunk.text}</blockquote>
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </>
  );
}

export function AnswerPanel(props: { state: AnswerPanelState }) {
  const id = `answer-${createUniqueId()}`;
  const response = () => props.state.kind === "result" ? props.state.response : undefined;

  return (
    <section class="answer-panel" aria-label="Answer and evidence">
      <p>Clinical decision support, not diagnosis.</p>
      <div role="status">
        {props.state.kind === "loading" ? "Finding evidence and preparing an answer…"
          : response()?.abstained ? "Insufficient evidence in the knowledge base to answer this question."
          : response() ? "Answer ready." : ""}
      </div>
      <div role="alert">
        {props.state.kind === "error" && <p class="error">{props.state.message}</p>}
      </div>
      <Show when={response()} keyed>
        {result => <AnswerResult response={result} id={id} />}
      </Show>
    </section>
  );
}
