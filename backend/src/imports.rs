use std::collections::{HashMap, HashSet};

use axum::{
    Json,
    extract::{State, rejection::JsonRejection},
};
use serde::{Deserialize, Serialize};

use crate::{
    AppState,
    db::documents::{self, NewPubmedDocument},
    error::AppError,
    python::{
        FetchRequest, IndexDocument, IndexPage, IndexRequest, IndexResult, PubmedDocument,
        ResolveRequest,
    },
};

const BATCH_SIZE: usize = 200;

#[derive(Deserialize)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum ImportRequest {
    Pmids { pmids: Vec<String> },
    Query { query: String, max_results: u32 },
}

#[derive(Serialize)]
pub(crate) struct Counts {
    total: usize,
    indexed: usize,
    failed: usize,
}

pub(crate) async fn pubmed(
    State(state): State<AppState>,
    body: Result<Json<ImportRequest>, JsonRejection>,
) -> Result<Json<Counts>, AppError> {
    let Json(request) = body.map_err(|e| AppError::BadRequest(e.to_string()))?;
    let resolve_ids = matches!(request, ImportRequest::Pmids { .. });
    let pmids = match request {
        ImportRequest::Query { query, max_results }
            if !query.trim().is_empty() && max_results > 0 =>
        {
            state
                .python
                .resolve(&ResolveRequest::ByQuery {
                    query,
                    max_results: Some(max_results),
                })
                .await?
                .pmids
        }
        ImportRequest::Pmids { pmids }
            if !pmids.is_empty() && pmids.iter().all(|p| !p.trim().is_empty()) =>
        {
            pmids
        }
        _ => {
            return Err(AppError::BadRequest(
                "expected PMIDs or a query and limit".into(),
            ));
        }
    };
    let mut seen = HashSet::new();
    let unique: Vec<_> = pmids
        .into_iter()
        .filter(|p| seen.insert(p.clone()))
        .collect();
    let mut indexed = 0;
    for batch in unique.chunks(BATCH_SIZE) {
        if resolve_ids {
            let request = ResolveRequest::ByPmids {
                pmids: batch.to_vec(),
                similar_per_pmid: None,
            };
            match state.python.resolve(&request).await {
                Ok(response) if response.pmids == batch => (),
                Ok(_) => {
                    tracing::warn!("unexpected resolved PMIDs");
                    continue;
                }
                Err(error) => {
                    tracing::warn!(?error, "PMID resolution failed");
                    continue;
                }
            }
        }
        indexed += import_batch(&state, batch).await?;
    }
    let total = unique.len();
    Ok(Json(Counts {
        total,
        indexed,
        failed: total - indexed,
    }))
}

async fn import_batch(state: &AppState, pmids: &[String]) -> Result<usize, AppError> {
    let fetched = match state
        .python
        .fetch(&FetchRequest {
            pmids: pmids.to_vec(),
        })
        .await
    {
        Ok(response) => response,
        Err(error) => {
            tracing::warn!(?error, "PubMed fetch failed");
            return Ok(0);
        }
    };
    let mut expected: HashSet<_> = pmids.iter().map(String::as_str).collect();
    let mut documents = Vec::new();
    for article in fetched.documents {
        if !expected.remove(article.pmid.as_str()) {
            continue;
        }
        match save(state, article).await {
            Ok(document) => documents.push(document),
            Err(error) => tracing::error!(?error, "could not save PubMed document"),
        }
    }
    if documents.is_empty() {
        return Ok(0);
    }
    let request = IndexRequest { documents };
    index_batch(state, request).await
}

async fn index_batch(state: &AppState, request: IndexRequest) -> Result<usize, AppError> {
    let mut outcomes = HashMap::new();
    let missing = match state.python.index(&request).await {
        Ok(response) => {
            for result in response.results {
                let (id, outcome) = match result {
                    IndexResult::Indexed { document_id, .. } => (document_id, Ok(())),
                    IndexResult::Failed { document_id, error } => (document_id, Err(error)),
                };
                outcomes.insert(id, outcome);
            }
            "Missing index result".to_owned()
        }
        Err(error) => {
            tracing::warn!(?error, "index batch failed");
            error.to_string()
        }
    };
    let mut indexed = 0;
    for document in request.documents {
        let id = document.document_id;
        match outcomes.get(&id) {
            Some(Ok(())) => {
                documents::mark_indexed(&state.pool, id).await?;
                indexed += 1;
            }
            Some(Err(error)) => documents::mark_failed(&state.pool, id, error).await?,
            None => documents::mark_failed(&state.pool, id, &missing).await?,
        }
    }
    Ok(indexed)
}

async fn save(state: &AppState, article: PubmedDocument) -> Result<IndexDocument, sqlx::Error> {
    let metadata = NewPubmedDocument {
        pmid: article.pmid,
        title: article.title,
        journal: article.journal,
        year: article.year,
        authors: article.authors,
        mesh_terms: article.mesh_terms,
    };
    let document_id = documents::insert_pending_pubmed(&state.pool, &metadata).await?;
    let mut text = metadata.title;
    if let Some(body) = article.r#abstract {
        text.push_str("\n\n");
        text.push_str(&body);
    }
    Ok(IndexDocument {
        document_id,
        pages: vec![IndexPage {
            page: None,
            section: Some("Abstract".into()),
            text,
        }],
    })
}
