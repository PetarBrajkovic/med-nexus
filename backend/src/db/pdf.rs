use serde::Serialize;
use sqlx::{MySqlConnection, MySqlPool, types::Json};
use uuid::Uuid;

use super::jobs::Job;

pub(crate) async fn register(
    tx: &mut MySqlConnection,
    document_id: Uuid,
    file_path: &str,
    original_filename: Option<&str>,
    actor: u64,
) -> Result<u64, sqlx::Error> {
    let job = sqlx::query(
        "INSERT INTO ingest_jobs (kind, params, status, total, started_by) VALUES ('pdf', ?, 'queued', 1, ?)",
    )
    .bind(Json(serde_json::json!({"document_id": document_id})))
    .bind(actor)
    .execute(&mut *tx)
    .await?;
    let job_id = job.last_insert_id();
    sqlx::query(
        "INSERT INTO documents (id, source, title, status, ingest_job_id, file_path, original_filename, uploaded_by)
         VALUES (?, 'pdf', ?, 'pending', ?, ?, ?, ?)",
    )
    .bind(document_id)
    .bind(original_filename.unwrap_or("Uploaded PDF"))
    .bind(job_id)
    .bind(file_path)
    .bind(original_filename)
    .bind(actor)
    .execute(tx)
    .await?;
    Ok(job_id)
}

#[derive(sqlx::FromRow)]
pub(crate) struct PdfJob {
    #[sqlx(flatten)]
    pub job: Job,
    pub document_id: Uuid,
    pub document_status: String,
    pub file_path: Option<String>,
    pub error: Option<String>,
    pub deleting: bool,
}

macro_rules! pdf_job {
    ($filter:literal) => {
        concat!(
            "SELECT j.id, CAST(j.kind AS CHAR) AS kind,
    CAST(j.status AS CHAR) AS status, j.total, j.indexed, j.failed, j.skipped,
    j.started_at, j.finished_at, d.id AS document_id,
    CAST(d.status AS CHAR) AS document_status, d.file_path, d.error, d.deleting
    FROM ingest_jobs j JOIN documents d ON d.ingest_job_id = j.id
    WHERE j.kind = 'pdf' AND d.source = 'pdf'",
            $filter
        )
    };
}

pub(crate) async fn find_job(
    conn: &mut MySqlConnection,
    id: u64,
    lock: bool,
) -> Result<Option<PdfJob>, sqlx::Error> {
    let select = if lock {
        sqlx::query("SELECT id FROM ingest_jobs WHERE id = ? FOR UPDATE")
            .bind(id)
            .fetch_optional(&mut *conn)
            .await?;
        pdf_job!(" AND j.id = ? FOR UPDATE")
    } else {
        pdf_job!(" AND j.id = ?")
    };
    sqlx::query_as(select).bind(id).fetch_optional(conn).await
}

pub(crate) async fn claim(pool: &MySqlPool) -> Result<Option<PdfJob>, sqlx::Error> {
    let job: Option<PdfJob> =
        sqlx::query_as(pdf_job!(" AND j.status = 'queued' ORDER BY j.id LIMIT 1"))
            .fetch_optional(pool)
            .await?;
    let Some(job) = job else { return Ok(None) };
    let claimed = sqlx::query(
        "UPDATE ingest_jobs SET status = 'running', started_at = CURRENT_TIMESTAMP
         WHERE id = ? AND kind = 'pdf' AND status = 'queued'",
    )
    .bind(job.job.id)
    .execute(pool)
    .await?;
    Ok((claimed.rows_affected() == 1).then_some(job))
}

pub(crate) async fn requeue(conn: &mut MySqlConnection, job: &PdfJob) -> Result<(), sqlx::Error> {
    sqlx::query(
        "UPDATE ingest_jobs SET status = 'queued', started_at = CURRENT_TIMESTAMP,
             finished_at = NULL, indexed = 0, failed = 0 WHERE id = ?",
    )
    .bind(job.job.id)
    .execute(&mut *conn)
    .await?;
    sqlx::query("UPDATE documents SET status = 'pending', error = NULL WHERE id = ?")
        .bind(job.document_id)
        .execute(conn)
        .await?;
    Ok(())
}

pub(crate) async fn complete(
    pool: &MySqlPool,
    job: &PdfJob,
    outcome: Result<(u32, PdfSummary), &'static str>,
) -> Result<(), sqlx::Error> {
    let mut tx = pool.begin().await?;
    let success = outcome.is_ok();
    let updated = sqlx::query(
        "UPDATE ingest_jobs SET status = 'completed', indexed = ?, failed = ?,
             finished_at = CURRENT_TIMESTAMP WHERE id = ? AND status = 'running' AND kind = 'pdf'",
    )
    .bind(u32::from(success))
    .bind(u32::from(!success))
    .bind(job.job.id)
    .execute(&mut *tx)
    .await?;
    if updated.rows_affected() != 1 {
        return Err(sqlx::Error::RowNotFound);
    }
    match outcome {
        Ok((page_count, summary)) => {
            replace_summary(&mut tx, &summary).await?;
            sqlx::query("UPDATE documents SET status = 'indexed', error = NULL, page_count = ? WHERE id = ?")
                .bind(page_count)
                .bind(job.document_id)
                .execute(&mut *tx)
                .await?;
        }
        Err(code) => {
            sqlx::query("UPDATE documents SET status = 'failed', error = ? WHERE id = ?")
                .bind(code)
                .bind(job.document_id)
                .execute(&mut *tx)
                .await?;
        }
    }
    tx.commit().await
}

#[derive(Debug, PartialEq, Eq, Serialize)]
pub struct SectionSummary {
    pub title: String,
    pub summary: String,
}

#[derive(Debug, PartialEq, Eq, Serialize)]
pub struct PdfSummary {
    pub document_id: Uuid,
    pub document_summary: String,
    pub section_summaries: Vec<SectionSummary>,
}

pub async fn save_summary(pool: &MySqlPool, summary: &PdfSummary) -> Result<(), sqlx::Error> {
    let mut tx = pool.begin().await?;
    replace_summary(&mut tx, summary).await?;
    tx.commit().await
}

async fn replace_summary(
    conn: &mut MySqlConnection,
    summary: &PdfSummary,
) -> Result<(), sqlx::Error> {
    let updated = sqlx::query("UPDATE documents SET summary = ? WHERE id = ? AND source = 'pdf'")
        .bind(&summary.document_summary)
        .bind(summary.document_id)
        .execute(&mut *conn)
        .await?;
    if updated.rows_affected() == 0 {
        return Err(sqlx::Error::RowNotFound);
    }
    sqlx::query("DELETE FROM section_summaries WHERE document_id = ?")
        .bind(summary.document_id)
        .execute(&mut *conn)
        .await?;
    const SECTIONS_PER_INSERT: usize = 1000;
    for (batch, sections) in summary
        .section_summaries
        .chunks(SECTIONS_PER_INSERT)
        .enumerate()
    {
        let mut insert = sqlx::QueryBuilder::new(
            "INSERT INTO section_summaries (document_id, section_index, title, summary) ",
        );
        insert
            .push_values(sections.iter().enumerate(), |mut row, (index, section)| {
                row.push_bind(summary.document_id)
                    .push_bind((batch * SECTIONS_PER_INSERT + index) as u32)
                    .push_bind(&section.title)
                    .push_bind(&section.summary);
            })
            .build()
            .execute(&mut *conn)
            .await?;
    }
    Ok(())
}

pub async fn find_summary(
    pool: &MySqlPool,
    document_id: Uuid,
) -> Result<Option<PdfSummary>, sqlx::Error> {
    let mut tx = pool.begin().await?;
    let document_summary: Option<String> = sqlx::query_scalar(
        "SELECT summary FROM documents
         WHERE id = ? AND source = 'pdf' AND summary IS NOT NULL FOR SHARE",
    )
    .bind(document_id)
    .fetch_optional(&mut *tx)
    .await?;
    let Some(document_summary) = document_summary else {
        return Ok(None);
    };
    let sections: Vec<(String, String)> = sqlx::query_as(
        "SELECT title, summary FROM section_summaries WHERE document_id = ? ORDER BY section_index",
    )
    .bind(document_id)
    .fetch_all(&mut *tx)
    .await?;
    tx.commit().await?;
    Ok(Some(PdfSummary {
        document_id,
        document_summary,
        section_summaries: sections
            .into_iter()
            .map(|(title, summary)| SectionSummary { title, summary })
            .collect(),
    }))
}
