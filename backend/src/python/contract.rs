use serde::{Deserialize, Serialize};
use uuid::Uuid;

#[derive(Debug, Deserialize)]
pub struct HealthResponse {
    pub status: String,
    pub qdrant: bool,
    pub ollama: bool,
}

#[derive(Debug, Serialize)]
#[serde(untagged)]
pub enum ResolveRequest<'a> {
    ByQuery {
        query: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        max_results: Option<u32>,
    },
    ByPmids {
        pmids: &'a [&'a str],
        #[serde(skip_serializing_if = "Option::is_none")]
        similar_per_pmid: Option<u32>,
    },
}

#[derive(Debug, Deserialize)]
pub struct ResolveResponse {
    pub pmids: Vec<String>,
}

#[derive(Debug, Serialize)]
pub struct FetchRequest<'a> {
    pub pmids: &'a [&'a str],
}

#[derive(Debug, Deserialize)]
pub struct FetchResponse {
    pub documents: Vec<PubmedDocument>,
    pub missing: Vec<String>,
}

#[derive(Debug, Deserialize)]
pub struct PubmedDocument {
    pub pmid: String,
    pub title: String,
    pub r#abstract: Option<String>,
    pub journal: Option<String>,
    pub year: Option<u16>,
    pub authors: Vec<String>,
    pub mesh_terms: Vec<String>,
}

#[derive(Debug, Serialize)]
pub struct IndexRequest {
    pub documents: Vec<IndexDocument>,
}

#[derive(Debug, Serialize)]
pub struct IndexDocument {
    pub document_id: Uuid,
    pub pages: Vec<IndexPage>,
}

#[derive(Debug, Serialize)]
pub struct IndexPage {
    pub page: Option<u32>,
    pub section: Option<String>,
    pub text: String,
}

#[derive(Debug, Deserialize)]
pub struct IndexResponse {
    pub results: Vec<IndexResult>,
}

#[derive(Debug, Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum IndexResult {
    Indexed { document_id: Uuid, chunk_count: u32 },
    Failed { document_id: Uuid, error: String },
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct SearchRequest {
    pub query: String,
    pub top_k: u32,
}

#[derive(Debug, Deserialize)]
pub struct SearchResponse {
    pub chunks: Vec<SearchChunk>,
}

#[derive(Debug, Deserialize, Serialize)]
pub struct SearchChunk {
    pub document_id: Uuid,
    pub chunk_index: u32,
    pub text: String,
    pub page: Option<u32>,
    pub section: Option<String>,
    pub score: f64,
}

#[derive(Serialize)]
pub(super) struct AnswerRequest<'a> {
    pub question: &'a str,
    pub top_k: u32,
    pub use_retrieval: bool,
}

#[derive(Debug, Deserialize)]
pub struct AnswerResponse {
    pub abstained: bool,
    pub reason: Option<String>,
    #[serde(deserialize_with = "Deserialize::deserialize")]
    pub answer: Option<String>,
    pub key_findings: Vec<KeyFinding>,
    pub citations: Vec<Citation>,
    pub chunks: Vec<SearchChunk>,
}

#[derive(Debug, Deserialize, Serialize)]
pub struct KeyFinding {
    pub text: String,
    pub citations: Vec<u32>,
}

#[derive(Debug, Deserialize, Serialize)]
pub struct Citation {
    pub marker: u32,
    pub document_id: Uuid,
    pub chunk_index: u32,
}
