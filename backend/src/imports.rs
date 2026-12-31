use std::collections::HashMap;

use axum::{
    Json,
    extract::{
        Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    http::StatusCode,
    response::{IntoResponse, Response},
};
use indexmap::{IndexMap, IndexSet};
use serde::{Deserialize, Serialize};
use sqlx::MySqlPool;
use tokio::{
    task::JoinHandle,
    time::{Duration, sleep},
};
use uuid::Uuid;

use crate::{
    AppState,
    audit::{self, Event},
    auth::{Admin, SignedIn, require_admin},
    db::{
        documents::{self, NewPubmedDocument},
        jobs,
    },
    error::AppError,
    pdf_ingest,
    python::{
        FetchRequest, IndexDocument, IndexPage, IndexRequest, IndexResult, PubmedDocument,
        ResolveRequest,
    },
};

pub(crate) static PUBMED_WRITER: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
const BATCH_SIZE: usize = 200;

pub(crate) async fn status(
    SignedIn(user): SignedIn,
    State(state): State<AppState>,
    path: Result<Path<u64>, PathRejection>,
) -> Result<Response, AppError> {
    let Path(id) = path.map_err(|error| AppError::BadRequest(error.to_string()))?;
    if let Some(job) = pdf_ingest::status(&state, id).await? {
        return Ok(Json(job).into_response());
    }
    let job = jobs::find(&state.pool, id)
        .await?
        .ok_or(AppError::NotFound)?;
    if job.kind != "pdf" {
        require_admin(&user)?;
    }
    Ok(Json(job).into_response())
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
    Admin(user): Admin,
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
    let mut tx = state.pool.begin().await?;
    let job_id = jobs::create_pubmed(&mut tx, &request, user.id).await?;
    audit::append(
        &mut *tx,
        Event::PubmedImported {
            actor: user.id,
            job_id,
        },
    )
    .await?;
    tx.commit().await?;
    launch(state.pool.clone(), job_id, run(state, job_id, request));
    Ok((StatusCode::ACCEPTED, Json(Accepted { job_id })))
}

pub(crate) async fn retry(
    SignedIn(user): SignedIn,
    State(state): State<AppState>,
    path: Result<Path<u64>, PathRejection>,
) -> Result<Response, AppError> {
    let Path(job_id) = path.map_err(|error| AppError::BadRequest(error.to_string()))?;
    let job = jobs::find(&state.pool, job_id)
        .await?
        .ok_or(AppError::NotFound)?;
    if job.kind == "pdf" {
        let accepted = pdf_ingest::retry(&state, job_id)
            .await?
            .ok_or(AppError::NotFound)?;
        return Ok((StatusCode::ACCEPTED, Json(accepted)).into_response());
    }
    require_admin(&user)?;
    if !jobs::reopen_pubmed(&state.pool, job_id).await? {
        let job = jobs::find(&state.pool, job_id)
            .await?
            .ok_or(AppError::NotFound)?;
        if job.status == "interrupted" && job.total == 0 {
            return Err(AppError::ImportUnresolved);
        }
        return Err(AppError::JobRunning);
    }
    launch(state.pool.clone(), job_id, retry_documents(state, job_id));
    Ok((StatusCode::ACCEPTED, Json(Accepted { job_id })).into_response())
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

async fn expand_pmids(
    state: &AppState,
    mut pmids: IndexSet<String>,
    similar_per_pmid: u32,
) -> Result<IndexSet<String>, AppError> {
    let seed_count = pmids.len();
    for start in (0..seed_count).step_by(BATCH_SIZE) {
        let end = (start + BATCH_SIZE).min(seed_count);
        let batch: Vec<_> = pmids[start..end].iter().map(String::as_str).collect();
        let request = ResolveRequest::ByPmids {
            pmids: &batch,
            similar_per_pmid: Some(similar_per_pmid),
        };
        let resolved = state.python.resolve(&request).await?;
        if !resolved.pmids.iter().take(batch.len()).eq(&batch) {
            return Err(AppError::ImportUnresolved);
        }
        pmids.extend(resolved.pmids.into_iter().skip(batch.len()));
    }
    Ok(pmids)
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
            (IndexSet::from_iter(resolved.pmids), false)
        }
        ImportRequest::Pmids {
            pmids,
            similar_per_pmid,
        } => {
            let seeds = IndexSet::from_iter(pmids);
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
    let unique: Vec<_> = unique.into_iter().collect();
    for batch in unique.chunks(BATCH_SIZE) {
        let _writer = PUBMED_WRITER.lock().await;
        let rows = documents::existing_pubmed(&state.pool, batch).await?;
        let existing: HashMap<_, _> = rows.iter().map(|row| (&row.pmid, row)).collect();
        let mut work = PendingBatch::new();
        for pmid in batch {
            let previous = match existing.get(pmid) {
                Some(row) if row.indexed || row.deleting => continue,
                Some(row) => Some(row.id),
                None => None,
            };
            work.insert(pmid, previous);
        }
        let skipped = batch.len() - work.len();
        if skipped > 0 {
            counts.skipped += skipped;
            jobs::progress(&state.pool, job_id, &counts).await?;
        }
        if !work.is_empty() {
            import_batch(&state, job_id, work, resolve_ids, &mut counts).await?;
        }
    }
    Ok(())
}

async fn retry_documents(state: AppState, job_id: u64) -> Result<(), AppError> {
    let _writer = PUBMED_WRITER.lock().await;
    let job = jobs::find(&state.pool, job_id)
        .await?
        .ok_or(AppError::NotFound)?;
    let mut rows = documents::job_documents(&state.pool, job_id).await?;
    let linked = rows.len();
    rows.retain(|row| !row.indexed);
    let already_indexed = linked - rows.len();
    let indexed = already_indexed.max(job.indexed as usize);
    let skipped = job.skipped as usize;
    let accounted = indexed + skipped + rows.len();
    let mut counts = jobs::Progress {
        total: accounted.max(job.total as usize),
        indexed,
        skipped,
        failed: (job.total as usize).saturating_sub(accounted),
    };
    jobs::progress(&state.pool, job_id, &counts).await?;
    for batch in rows.chunks(BATCH_SIZE) {
        let work = batch
            .iter()
            .map(|row| (row.pmid.as_str(), Some(row.id)))
            .collect();
        import_batch(&state, job_id, work, false, &mut counts).await?;
    }
    Ok(())
}

type PendingBatch<'a> = IndexMap<&'a str, Option<Uuid>>;

async fn import_batch(
    state: &AppState,
    job_id: u64,
    mut pending: PendingBatch<'_>,
    resolve_ids: bool,
    counts: &mut jobs::Progress,
) -> Result<(), AppError> {
    let pmids: Vec<_> = pending.keys().copied().collect();
    let (articles, missing) = match fetch_articles(state, &pmids, resolve_ids).await {
        Ok(articles) => (articles, "Missing PubMed article".to_owned()),
        Err(error) => {
            tracing::warn!(job_id, %error, "could not fetch PubMed articles");
            (Vec::new(), error)
        }
    };
    let mut documents = Vec::new();
    for article in articles {
        let Some(previous) = pending.swap_remove(article.pmid.as_str()) else {
            continue;
        };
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
    for id in pending.into_values().flatten() {
        documents::fail_pubmed(&state.pool, id, job_id, &missing).await?;
    }
    let indexed = if documents.is_empty() {
        0
    } else {
        index_batch(state, IndexRequest { documents }).await?
    };
    counts.indexed += indexed;
    counts.failed += pmids.len() - indexed;
    jobs::progress(&state.pool, job_id, counts).await?;
    Ok(())
}

async fn fetch_articles(
    state: &AppState,
    pmids: &[&str],
    resolve_ids: bool,
) -> Result<Vec<PubmedDocument>, String> {
    if resolve_ids {
        let request = ResolveRequest::ByPmids {
            pmids,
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
        .fetch(&FetchRequest { pmids })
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
        let actor = sqlx::query("INSERT INTO users (email, password_hash, role) VALUES ('admin@example.org', '', 'admin')")
            .execute(&pool).await.unwrap().last_insert_id();
        let id = jobs::create_pubmed(
            &mut pool.acquire().await.unwrap(),
            &serde_json::json!({"pmids":["1","2"]}),
            actor,
        )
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
