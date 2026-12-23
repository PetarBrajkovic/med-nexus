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
use uuid::Uuid;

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

static PUBMED_WRITER: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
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
    Pmids {
        pmids: Vec<String>,
        #[serde(default, skip_serializing_if = "is_zero")]
        similar_per_pmid: u32,
    },
    Query {
        query: String,
        max_results: u32,
    },
}

fn is_zero(value: &u32) -> bool {
    *value == 0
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
        ImportRequest::Pmids { pmids, .. } => {
            !pmids.is_empty() && pmids.iter().all(|p| !p.trim().is_empty())
        }
    };
    if !valid {
        return Err(AppError::BadRequest(
            "expected PMIDs or a query and limit".into(),
        ));
    }
    let job_id = jobs::create_pubmed(&state.pool, &request).await?;
    launch(state.pool.clone(), job_id, run(state, job_id, request));
    Ok((StatusCode::ACCEPTED, Json(Accepted { job_id })))
}

pub(crate) async fn retry(
    State(state): State<AppState>,
    path: Result<Path<u64>, PathRejection>,
) -> Result<(StatusCode, Json<Accepted>), AppError> {
    let Path(job_id) = path.map_err(|error| AppError::BadRequest(error.to_string()))?;
    if !jobs::reopen_pubmed(&state.pool, job_id).await? {
        let job = jobs::find(&state.pool, job_id)
            .await?
            .ok_or(AppError::NotFound)?;
        if job.kind != "pubmed" && job.status != "running" {
            return Err(AppError::BadRequest("expected a PubMed job".into()));
        }
        if job.status == "interrupted" && job.total == 0 {
            return Err(AppError::ImportUnresolved);
        }
        return Err(AppError::JobRunning);
    }
    launch(state.pool.clone(), job_id, retry_documents(state, job_id));
    Ok((StatusCode::ACCEPTED, Json(Accepted { job_id })))
}

fn launch(
    pool: MySqlPool,
    job_id: u64,
    work: impl Future<Output = Result<(), AppError>> + Send + 'static,
) {
    tokio::spawn(async move {
        supervise(&pool, job_id, tokio::spawn(work)).await;
    });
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

fn unique_pmids(mut pmids: Vec<String>) -> Vec<String> {
    let mut seen = HashSet::new();
    pmids.retain(|pmid| seen.insert(pmid.clone()));
    pmids
}

async fn expand_pmids(
    state: &AppState,
    seeds: Vec<String>,
    similar_per_pmid: u32,
) -> Result<Vec<String>, AppError> {
    let mut expanded = seeds.clone();
    for batch in seeds.chunks(BATCH_SIZE) {
        let request = ResolveRequest::ByPmids {
            pmids: batch.to_vec(),
            similar_per_pmid: Some(similar_per_pmid),
        };
        let resolved = state.python.resolve(&request).await?;
        if !resolved.pmids.starts_with(batch) {
            return Err(AppError::ImportUnresolved);
        }
        expanded.extend(resolved.pmids.into_iter().skip(batch.len()));
    }
    Ok(unique_pmids(expanded))
}

async fn run(state: AppState, job_id: u64, request: ImportRequest) -> Result<(), AppError> {
    let (unique, resolve_ids) = match request {
        ImportRequest::Query { query, max_results } => {
            let resolved = state
                .python
                .resolve(&ResolveRequest::ByQuery {
                    query,
                    max_results: Some(max_results),
                })
                .await?;
            (unique_pmids(resolved.pmids), false)
        }
        ImportRequest::Pmids {
            pmids,
            similar_per_pmid,
        } => {
            let seeds = unique_pmids(pmids);
            if similar_per_pmid == 0 {
                (seeds, true)
            } else {
                (expand_pmids(&state, seeds, similar_per_pmid).await?, false)
            }
        }
    };
    let mut counts = jobs::Progress {
        total: unique.len(),
        ..Default::default()
    };
    jobs::progress(&state.pool, job_id, &counts).await?;
    for batch in unique.chunks(BATCH_SIZE) {
        let _writer = PUBMED_WRITER.lock().await;
        let rows = documents::existing_pubmed(&state.pool, batch).await?;
        let mut existing = HashMap::new();
        let mut indexed = HashSet::new();
        for row in rows {
            if row.indexed {
                indexed.insert(row.pmid);
            } else {
                existing.insert(row.pmid, row.id);
            }
        }
        let work: Vec<_> = batch
            .iter()
            .filter(|p| !indexed.contains(*p))
            .cloned()
            .collect();
        let skipped = batch.len() - work.len();
        counts.skipped += skipped;
        if skipped > 0 && !work.is_empty() {
            jobs::progress(&state.pool, job_id, &counts).await?;
        }
        let successes = import_batch(&state, job_id, &work, resolve_ids, &existing).await?;
        counts.indexed += successes;
        counts.failed += work.len() - successes;
        jobs::progress(&state.pool, job_id, &counts).await?;
    }
    Ok(())
}

async fn retry_documents(state: AppState, job_id: u64) -> Result<(), AppError> {
    let _writer = PUBMED_WRITER.lock().await;
    let job = jobs::find(&state.pool, job_id)
        .await?
        .ok_or(AppError::NotFound)?;
    let rows = documents::job_documents(&state.pool, job_id).await?;
    let mut pmids = Vec::new();
    let mut existing = HashMap::new();
    let mut already_indexed = 0;
    for row in rows {
        if row.indexed {
            already_indexed += 1;
        } else {
            pmids.push(row.pmid.clone());
            existing.insert(row.pmid, row.id);
        }
    }
    let indexed = already_indexed.max(job.indexed as usize);
    let skipped = job.skipped as usize;
    let accounted = indexed + skipped + pmids.len();
    let mut counts = jobs::Progress {
        total: accounted.max(job.total as usize),
        indexed,
        skipped,
        failed: (job.total as usize).saturating_sub(accounted),
    };
    jobs::progress(&state.pool, job_id, &counts).await?;
    for batch in pmids.chunks(BATCH_SIZE) {
        let successes = import_batch(&state, job_id, batch, false, &existing).await?;
        counts.indexed += successes;
        counts.failed += batch.len() - successes;
        jobs::progress(&state.pool, job_id, &counts).await?;
    }
    Ok(())
}

async fn import_batch(
    state: &AppState,
    job_id: u64,
    pmids: &[String],
    resolve_ids: bool,
    existing: &HashMap<String, Uuid>,
) -> Result<usize, AppError> {
    if pmids.is_empty() {
        return Ok(0);
    }
    let (articles, missing) = match fetch_articles(state, pmids, resolve_ids).await {
        Ok(articles) => (articles, "Missing PubMed article".to_owned()),
        Err(error) => {
            tracing::warn!(job_id, %error, "could not fetch PubMed articles");
            (Vec::new(), error)
        }
    };
    let mut expected: HashSet<_> = pmids.iter().map(String::as_str).collect();
    let mut documents = Vec::new();
    for article in articles {
        if !expected.remove(article.pmid.as_str()) {
            continue;
        }
        let previous = existing.get(&article.pmid).copied();
        match save(state, job_id, article, previous).await {
            Ok(document) => documents.push(document),
            Err(sqlx::Error::Database(error))
                if error.is_unique_violation()
                    || error.code().is_some_and(|code| code.starts_with("22")) =>
            {
                tracing::warn!(job_id, ?error, "invalid or duplicate PubMed document");
                if let Some(id) = previous {
                    documents::fail_pubmed(&state.pool, id, job_id, "Invalid PubMed metadata")
                        .await?;
                }
            }
            Err(error) => return Err(error.into()),
        }
    }
    for pmid in expected {
        if let Some(&id) = existing.get(pmid) {
            documents::fail_pubmed(&state.pool, id, job_id, &missing).await?;
        }
    }
    if documents.is_empty() {
        return Ok(0);
    }
    let request = IndexRequest { documents };
    index_batch(state, request).await
}

async fn fetch_articles(
    state: &AppState,
    pmids: &[String],
    resolve_ids: bool,
) -> Result<Vec<PubmedDocument>, String> {
    if resolve_ids {
        let request = ResolveRequest::ByPmids {
            pmids: pmids.to_vec(),
            similar_per_pmid: None,
        };
        let resolved = state
            .python
            .resolve(&request)
            .await
            .map_err(|error| error.to_string())?;
        if resolved.pmids != pmids {
            return Err("Unexpected resolved PMIDs".into());
        }
    }
    state
        .python
        .fetch(&FetchRequest {
            pmids: pmids.to_vec(),
        })
        .await
        .map(|response| response.documents)
        .map_err(|error| error.to_string())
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
    previous: Option<Uuid>,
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
    let document_id = match previous {
        Some(id) => {
            documents::reuse_pubmed(&state.pool, id, &metadata).await?;
            id
        }
        None => documents::insert_pending_pubmed(&state.pool, &metadata).await?,
    };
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
        jobs::progress(
            &pool,
            id,
            &jobs::Progress {
                total: 2,
                indexed: 1,
                ..Default::default()
            },
        )
        .await
        .unwrap();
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
