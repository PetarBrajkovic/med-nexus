use chrono::{DateTime, Utc};
use serde::Serialize;
use sqlx::MySqlPool;

#[derive(Serialize)]
pub(crate) struct Job {
    id: u64,
    kind: String,
    status: String,
    total: u32,
    indexed: u32,
    failed: u32,
    skipped: u32,
    started_at: DateTime<Utc>,
    finished_at: Option<DateTime<Utc>>,
}

pub(crate) async fn find(pool: &MySqlPool, id: u64) -> Result<Option<Job>, sqlx::Error> {
    sqlx::query_as!(
        Job,
        r#"SELECT id, kind AS "kind: String", status AS "status: String",
                  total, indexed, failed, skipped, started_at, finished_at
           FROM ingest_jobs WHERE id = ?"#,
        id,
    )
    .fetch_optional(pool)
    .await
}

pub(crate) async fn create_pubmed(
    pool: &MySqlPool,
    params: &impl Serialize,
) -> Result<u64, sqlx::Error> {
    let result = sqlx::query!(
        "INSERT INTO ingest_jobs (kind, params) VALUES ('pubmed', ?)",
        sqlx::types::Json(params),
    )
    .execute(pool)
    .await?;
    Ok(result.last_insert_id())
}

pub(crate) async fn progress(
    pool: &MySqlPool,
    id: u64,
    total: usize,
    indexed: usize,
    failed: usize,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "UPDATE ingest_jobs SET total = ?, indexed = ?, failed = ? WHERE id = ?",
        total as u64,
        indexed as u64,
        failed as u64,
        id,
    )
    .execute(pool)
    .await?;
    Ok(())
}

pub(crate) async fn finish(pool: &MySqlPool, id: u64, status: &str) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "UPDATE ingest_jobs SET status = ?, finished_at = CURRENT_TIMESTAMP
         WHERE id = ? AND status = 'running'",
        status,
        id,
    )
    .execute(pool)
    .await?;
    Ok(())
}
