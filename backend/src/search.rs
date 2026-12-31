use axum::{
    Json,
    extract::{State, rejection::JsonRejection},
};
use serde::Serialize;
use uuid::Uuid;

use crate::{
    AppState,
    auth::SignedIn,
    db::documents,
    error::AppError,
    history::{self, HistoryKind},
    python::SearchRequest,
};

#[derive(Serialize)]
pub(crate) struct SearchResults {
    results: Vec<Evidence>,
}

#[derive(Serialize)]
struct Evidence {
    document_id: Uuid,
    title: String,
    pmid: Option<String>,
    url: Option<String>,
    journal: Option<String>,
    year: Option<u16>,
    text: String,
    section: Option<String>,
    page: Option<u32>,
    score: f64,
}

pub(crate) async fn search(
    SignedIn(user): SignedIn,
    State(state): State<AppState>,
    body: Result<Json<SearchRequest>, JsonRejection>,
) -> Result<Json<SearchResults>, AppError> {
    let Json(request) = body.map_err(|error| AppError::BadRequest(error.to_string()))?;
    if request.query.trim().is_empty() || !(1..=20).contains(&request.top_k) {
        return Err(AppError::BadRequest(
            "expected a query and top_k from 1 to 20".into(),
        ));
    }

    let chunks = state.python.search(&request).await?.chunks;
    let ids: Vec<_> = chunks.iter().map(|chunk| chunk.document_id).collect();
    let documents = documents::evidence_metadata(&state.pool, &ids).await?;

    let mut results = Vec::new();
    for chunk in chunks {
        let Some(doc) = documents.get(&chunk.document_id) else {
            tracing::warn!(document_id = %chunk.document_id, chunk_index = chunk.chunk_index, "dropping search chunk without a document");
            continue;
        };
        results.push(Evidence {
            document_id: doc.id,
            title: doc.title.clone(),
            pmid: doc.pmid.clone(),
            url: doc.pubmed_url(),
            journal: doc.journal.clone(),
            year: doc.year,
            text: chunk.text,
            section: chunk.section,
            page: chunk.page,
            score: chunk.score,
        });
    }
    let response = SearchResults { results };
    history::append(
        &state.pool,
        user.id,
        HistoryKind::Search,
        &request.query,
        false,
        &response,
    )
    .await?;
    Ok(Json(response))
}
