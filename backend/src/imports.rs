use std::collections::{HashMap, HashSet};

use axum::{
    Json,
    extract::{
        Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    http::StatusCode,
};
use serde::{Deserialize, Serialize};
use sqlx::MySqlPool;
use tokio::{
    task::JoinHandle,
    time::{Duration, sleep},
};

use crate::{
    AppState,
    db::{
        documents::{self, NewPubmedDocument},
        jobs,
    },
    error::AppError,
    python::{
        FetchRequest, IndexDocument, IndexPage, IndexRequest, IndexResult, PubmedDocument,
        ResolveRequest,
    },
};

const BATCH_SIZE: usize = 200;

pub(crate) async fn status(
    State(state): State<AppState>,
    path: Result<Path<u64>, PathRejection>,
) -> Result<Json<jobs::Job>, AppError> {
    let Path(id) = path.map_err(|error| AppError::BadRequest(error.to_string()))?;
    let job = jobs::find(&state.pool, id)
        .await?
        .ok_or(AppError::NotFound)?;
    Ok(Json(job))
}

#[derive(Deserialize, Serialize)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum ImportRequest {
    Pmids { pmids: Vec<String> },
    Query { query: String, max_results: u32 },
}

#[derive(Serialize)]
pub(crate) struct Accepted {
    job_id: u64,
}

pub(crate) async fn pubmed(
    State(state): State<AppState>,
    body: Result<Json<ImportRequest>, JsonRejection>,
) -> Result<(StatusCode, Json<Accepted>), AppError> {
    let Json(request) = body.map_err(|e| AppError::BadRequest(e.to_string()))?;
    let valid = match &request {
        ImportRequest::Query { query, max_results } => !query.trim().is_empty() && *max_results > 0,
        ImportRequest::Pmids { pmids } => {
            !pmids.is_empty() && pmids.iter().all(|p| !p.trim().is_empty())
        }
    };
    if !valid {
        return Err(AppError::BadRequest(
            "expected PMIDs or a query and limit".into(),
        ));
    }
    let job_id = jobs::create_pubmed(&state.pool, &request).await?;
    let pool = state.pool.clone();
    tokio::spawn(async move {
        let worker = tokio::spawn(run(state, job_id, request));
        supervise(&pool, job_id, worker).await;
    });
    Ok((StatusCode::ACCEPTED, Json(Accepted { job_id })))
}

async fn supervise(pool: &MySqlPool, job_id: u64, worker: JoinHandle<Result<(), AppError>>) {
    let status = match worker.await {
        Ok(Ok(())) => "completed",
        Ok(Err(error)) => {
            tracing::error!(job_id, ?error, "import failed");
            "interrupted"
        }
        Err(error) => {
            tracing::error!(job_id, ?error, "import worker stopped unexpectedly");
            "interrupted"
        }
    };
    let mut backoff_ms = 1_000;
    while let Err(error) = jobs::finish(pool, job_id, status).await {
        tracing::error!(job_id, status, ?error, "could not persist final job status");
        if pool.is_closed() {
            return;
        }
        let delay_ms = rand::random_range(backoff_ms / 2..=backoff_ms);
        sleep(Duration::from_millis(delay_ms)).await;
        backoff_ms = (backoff_ms * 2).min(30_000);
    }
}

async fn run(state: AppState, job_id: u64, request: ImportRequest) -> Result<(), AppError> {
    let resolve_ids = matches!(request, ImportRequest::Pmids { .. });
    let pmids = match request {
        ImportRequest::Query { query, max_results } => {
            state
                .python
                .resolve(&ResolveRequest::ByQuery {
                    query,
                    max_results: Some(max_results),
                })
                .await?
                .pmids
        }
        ImportRequest::Pmids { pmids } => pmids,
    };
    let mut seen = HashSet::new();
    let unique: Vec<_> = pmids
        .into_iter()
        .filter(|p| seen.insert(p.clone()))
        .collect();
    let total = unique.len();
    let mut indexed = 0;
    let mut failed = 0;
    jobs::progress(&state.pool, job_id, total, indexed, failed).await?;
    for batch in unique.chunks(BATCH_SIZE) {
        let successes = import_batch(&state, job_id, batch, resolve_ids).await?;
        indexed += successes;
        failed += batch.len() - successes;
        jobs::progress(&state.pool, job_id, total, indexed, failed).await?;
    }
    Ok(())
}

async fn import_batch(
    state: &AppState,
    job_id: u64,
    pmids: &[String],
    resolve_ids: bool,
) -> Result<usize, AppError> {
    if resolve_ids {
        let request = ResolveRequest::ByPmids {
            pmids: pmids.to_vec(),
            similar_per_pmid: None,
        };
        match state.python.resolve(&request).await {
            Ok(response) if response.pmids == pmids => (),
            Ok(_) => {
                tracing::warn!(job_id, "unexpected resolved PMIDs");
                return Ok(0);
            }
            Err(error) => {
                tracing::warn!(job_id, ?error, "PMID resolution failed");
                return Ok(0);
            }
        }
    }
    let fetched = match state
        .python
        .fetch(&FetchRequest {
            pmids: pmids.to_vec(),
        })
        .await
    {
        Ok(response) => response,
        Err(error) => {
            tracing::warn!(job_id, ?error, "PubMed fetch failed");
            return Ok(0);
        }
    };
    let mut expected: HashSet<_> = pmids.iter().map(String::as_str).collect();
    let mut documents = Vec::new();
    for article in fetched.documents {
        if !expected.remove(article.pmid.as_str()) {
            continue;
        }
        match save(state, job_id, article).await {
            Ok(document) => documents.push(document),
            Err(sqlx::Error::Database(error))
                if error.is_unique_violation()
                    || error.code().is_some_and(|code| code.starts_with("22")) =>
            {
                tracing::warn!(job_id, ?error, "invalid or duplicate PubMed document");
            }
            Err(error) => return Err(error.into()),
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

async fn save(
    state: &AppState,
    job_id: u64,
    article: PubmedDocument,
) -> Result<IndexDocument, sqlx::Error> {
    let metadata = NewPubmedDocument {
        ingest_job_id: Some(job_id),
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

#[cfg(test)]
mod tests {
    use super::*;
    use sqlx::mysql::MySqlPoolOptions;
    use tokio::time::timeout;

    #[sqlx::test]
    async fn panic_preserves_progress_and_retries_the_terminal_write(pool: MySqlPool) {
        let id = jobs::create_pubmed(&pool, &serde_json::json!({"pmids":["1","2"]}))
            .await
            .unwrap();
        jobs::progress(&pool, id, 2, 1, 0).await.unwrap();
        let limited = MySqlPoolOptions::new()
            .max_connections(1)
            .acquire_timeout(Duration::from_millis(100))
            .connect_with((*pool.connect_options()).clone())
            .await
            .unwrap();
        let held = limited.acquire().await.unwrap();
        let worker = tokio::spawn(async { panic!("worker panic") });
        let supervisor = supervise(&limited, id, worker);
        tokio::pin!(supervisor);
        assert!(
            timeout(Duration::from_millis(350), &mut supervisor)
                .await
                .is_err()
        );
        drop(held);
        timeout(Duration::from_secs(5), supervisor).await.unwrap();
        let job = serde_json::to_value(jobs::find(&pool, id).await.unwrap().unwrap()).unwrap();
        assert_eq!(job["status"], "interrupted");
        assert!(job["finished_at"].is_string());
        assert_eq!(job["indexed"], 1);
        assert_eq!(job["failed"], 0);
    }
}
