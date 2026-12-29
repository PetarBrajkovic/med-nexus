from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    RootModel,
    StrictBool,
    StringConstraints,
)

UInt32 = Annotated[int, Field(strict=True, ge=0, le=2**32 - 1)]
PositiveUInt32 = Annotated[UInt32, Field(gt=0)]
NonBlank = Annotated[str, StringConstraints(pattern=r"\S")]
Decision = Literal["yes", "no", "maybe"]


class HealthResponse(BaseModel):
    status: Literal["ok"]
    qdrant: StrictBool
    ollama: StrictBool
    ollama_model: NonBlank
    ollama_model_ready: StrictBool


class ResolveByQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: NonBlank
    max_results: PositiveUInt32 | None = None


class ResolveByPmids(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pmids: list[NonBlank] = Field(min_length=1)
    similar_per_pmid: UInt32 | None = None


class ResolveRequest(RootModel[ResolveByQuery | ResolveByPmids]):
    pass


class ResolveResponse(BaseModel):
    pmids: list[str]


class FetchRequest(BaseModel):
    pmids: list[NonBlank] = Field(min_length=1, max_length=200)


class PubmedDocument(BaseModel):
    pmid: str
    title: str
    abstract: str | None = None
    journal: str | None = None
    year: Annotated[int, Field(strict=True, ge=0, le=65535)] | None = None
    authors: list[str]
    mesh_terms: list[str]


class FetchResponse(BaseModel):
    documents: list[PubmedDocument]
    missing: list[str]


class PdfPage(BaseModel):
    page: PositiveUInt32
    text: str


class PdfSection(BaseModel):
    title: NonBlank
    start_page: PositiveUInt32
    text: str


class PdfExtractResponse(BaseModel):
    page_count: PositiveUInt32
    pages: list[PdfPage]
    sections: list[PdfSection]


class IndexPage(BaseModel):
    page: UInt32 | None = None
    section: str | None = None
    text: str


class IndexDocument(BaseModel):
    document_id: UUID
    pages: list[IndexPage]


class IndexRequest(BaseModel):
    documents: list[IndexDocument]


class Indexed(BaseModel):
    document_id: UUID
    status: Literal["indexed"]
    chunk_count: UInt32


class Failed(BaseModel):
    document_id: UUID
    status: Literal["failed"]
    error: str


IndexResult = Annotated[Indexed | Failed, Field(discriminator="status")]


class IndexResponse(BaseModel):
    results: list[IndexResult]


class SummarySection(BaseModel):
    title: NonBlank
    text: str


class SummarizeRequest(BaseModel):
    document_id: UUID
    sections: list[SummarySection] = Field(min_length=1)


class SectionSummary(BaseModel):
    title: NonBlank
    summary: NonBlank


class SummarizeResponse(BaseModel):
    document_summary: NonBlank
    section_summaries: list[SectionSummary]


class SearchRequest(BaseModel):
    query: NonBlank
    top_k: PositiveUInt32
    retrieval: Literal["dense", "sparse", "hybrid"] = "hybrid"
    rerank: StrictBool = True


class SearchChunk(BaseModel):
    document_id: UUID
    chunk_index: UInt32
    text: str
    page: UInt32 | None = None
    section: str | None = None
    score: FiniteFloat


class SearchResponse(BaseModel):
    chunks: list[SearchChunk]


class AnswerRequest(BaseModel):
    question: NonBlank
    top_k: PositiveUInt32
    use_retrieval: StrictBool = True
    decision: StrictBool = False


class KeyFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: NonBlank
    citations: list[PositiveUInt32]


class Citation(BaseModel):
    marker: PositiveUInt32
    document_id: UUID
    chunk_index: UInt32


class Answered(BaseModel):
    abstained: Literal[False]
    answer: NonBlank
    key_findings: list[KeyFinding]
    citations: list[Citation]
    chunks: list[SearchChunk]
    decision: Decision | None = None


class Abstained(BaseModel):
    abstained: Literal[True]
    reason: Literal["insufficient_evidence"]
    answer: None
    key_findings: list[KeyFinding] = Field(max_length=0)
    citations: list[Citation] = Field(max_length=0)
    chunks: list[SearchChunk]
    decision: None = None


AnswerResponse = Annotated[Answered | Abstained, Field(discriminator="abstained")]
