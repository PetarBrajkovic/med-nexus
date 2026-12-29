use std::{fmt, marker::PhantomData};

use serde::{
    Deserialize, Deserializer, Serialize,
    de::{MapAccess, Visitor, value::MapAccessDeserializer},
};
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

#[derive(Debug, Deserialize)]
pub struct PdfExtraction {
    pub page_count: u32,
    pub pages: Vec<PdfPage>,
    pub sections: Vec<PdfSection>,
}

#[derive(Debug, Deserialize)]
pub struct PdfPage {
    pub page: u32,
    pub text: String,
}

#[derive(Debug, Deserialize)]
pub struct PdfSection {
    pub title: String,
    pub start_page: u32,
    pub text: String,
}

#[derive(Debug, Serialize)]
pub struct SummaryRequest<'a> {
    pub document_id: Uuid,
    pub sections: Vec<SummarySection<'a>>,
}

#[derive(Debug, Serialize)]
pub struct SummarySection<'a> {
    pub title: String,
    pub text: &'a str,
}

#[derive(Debug, Deserialize)]
pub struct SummaryResponse {
    pub document_summary: String,
    pub section_summaries: Vec<SummarySectionResult>,
}

#[derive(Debug, Deserialize)]
pub struct SummarySectionResult {
    pub title: String,
    pub summary: String,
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
    #[serde(deserialize_with = "deserialize_object_vec")]
    pub key_findings: Vec<KeyFinding>,
    #[serde(deserialize_with = "deserialize_object_vec")]
    pub citations: Vec<Citation>,
    #[serde(deserialize_with = "deserialize_object_vec")]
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

pub(super) struct JsonObject<T>(pub T);

impl<'de, T: Deserialize<'de>> Deserialize<'de> for JsonObject<T> {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct ObjectVisitor<T>(PhantomData<T>);

        impl<'de, T: Deserialize<'de>> Visitor<'de> for ObjectVisitor<T> {
            type Value = JsonObject<T>;

            fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                formatter.write_str("a JSON object")
            }

            fn visit_map<M: MapAccess<'de>>(self, map: M) -> Result<Self::Value, M::Error> {
                T::deserialize(MapAccessDeserializer::new(map)).map(JsonObject)
            }
        }

        deserializer.deserialize_map(ObjectVisitor(PhantomData))
    }
}

fn deserialize_object_vec<'de, D, T>(deserializer: D) -> Result<Vec<T>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    let objects = Vec::<JsonObject<T>>::deserialize(deserializer)?;
    Ok(objects.into_iter().map(|JsonObject(value)| value).collect())
}
