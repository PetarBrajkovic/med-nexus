use chrono::{DateTime, Utc};
use serde::Serialize;
use sqlx::{MySqlConnection, MySqlPool};

#[derive(Serialize, sqlx::FromRow)]
pub(crate) struct Job {
    pub id: u64,
    pub kind: String,
    pub status: String,
    pub total: u32,
    pub indexed: u32,
    failed: u32,
    pub skipped: u32,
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
    conn: &mut MySqlConnection,
    params: &impl Serialize,
    actor: u64,
) -> Result<u64, sqlx::Error> {
    let result =
        sqlx::query("INSERT INTO ingest_jobs (kind, params, started_by) VALUES ('pubmed', ?, ?)")
            .bind(sqlx::types::Json(params))
            .bind(actor)
            .execute(conn)
            .await?;
    Ok(result.last_insert_id())
}

pub async fn interrupt_running(pool: &MySqlPool) -> Result<u64, sqlx::Error> {
    let result = sqlx::query!(
        "UPDATE ingest_jobs SET status = 'interrupted', finished_at = CURRENT_TIMESTAMP
         WHERE status = 'running'",
    )
    .execute(pool)
    .await?;
    Ok(result.rows_affected())
}

pub(crate) async fn reopen_pubmed(pool: &MySqlPool, id: u64) -> Result<bool, sqlx::Error> {
    let result = sqlx::query!(
        "UPDATE ingest_jobs SET status = 'running', finished_at = NULL
        WHERE id = ? AND kind = 'pubmed'
          AND (status = 'completed' OR (status = 'interrupted' AND total > 0))",
        id
    )
    .execute(pool)
    .await?;
    Ok(result.rows_affected() == 1)
}

#[derive(Default)]
pub(crate) struct Progress {
    pub total: usize,
    pub indexed: usize,
    pub failed: usize,
    pub skipped: usize,
}

pub(crate) async fn progress(
    pool: &MySqlPool,
    id: u64,
    counts: &Progress,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "UPDATE ingest_jobs SET total = ?, indexed = ?, failed = ?, skipped = ? WHERE id = ?",
        counts.total as u64,
        counts.indexed as u64,
        counts.failed as u64,
        counts.skipped as u64,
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
