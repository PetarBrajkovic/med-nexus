export type AnswerChunk = {
  document_id: string;
  chunk_index: number;
  text: string;
  page: number | null;
  section: string | null;
  score: number;
};

export type AnswerCitation = {
  marker: number;
  document_id: string;
  chunk_index: number;
  title: string;
  pmid: string | null;
  url: string | null;
};

export type AnswerFinding = { text: string; citations: number[] };

export type AnswerResponse =
  | {
      abstained: false;
      answer: string;
      key_findings: AnswerFinding[];
      citations: AnswerCitation[];
      chunks: AnswerChunk[];
    }
  | {
      abstained: true;
      reason: "insufficient_evidence";
      answer: null;
      key_findings: [];
      citations: [];
      chunks: AnswerChunk[];
    };

export type AnswerPanelState =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "result"; response: AnswerResponse }
  | { kind: "error"; message: string };
