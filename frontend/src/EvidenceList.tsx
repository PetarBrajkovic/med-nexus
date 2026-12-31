import { For } from "solid-js";
import type { Evidence } from "./search";

function EvidenceItem(props: { evidence: Evidence }) {
  const { title, pmid, url, journal, year, section, page, score, text } = props.evidence;
  const publication = [journal, year].filter(value => value !== null && value !== "").join(" · ");
  const pubmedUrl = pmid && /^\d+$/.test(pmid) && url === `https://pubmed.ncbi.nlm.nih.gov/${pmid}/`
    ? url
    : null;

  return (
    <li>
      <h3>{title}</h3>
      {pmid && <p>{pubmedUrl ? <a href={pubmedUrl}>PMID {pmid}</a> : <>PMID {pmid}</>}</p>}
      {publication && <p>{publication}</p>}
      {section && <p>Section: {section}</p>}
      {page != null && <p>Page {page}</p>}
      {score != null && <p>Score: {score}</p>}
      <blockquote>{text}</blockquote>
    </li>
  );
}

export function EvidenceList(props: { evidence: Evidence[] }) {
  return (
    <ol class="evidence-list">
      <For each={props.evidence}>{item => <EvidenceItem evidence={item} />}</For>
    </ol>
  );
}
