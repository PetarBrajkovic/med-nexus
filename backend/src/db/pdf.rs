use serde::Serialize;
use sqlx::{MySqlConnection, MySqlPool, types::Json};
use uuid::Uuid;

pub(crate) async fn register(
    tx: &mut MySqlConnection,
    document_id: Uuid,
    file_path: &str,
    original_filename: Option<&str>,
) -> Result<u64, sqlx::Error> {
    let job = sqlx::query(
        "INSERT INTO ingest_jobs (kind, params, status, total) VALUES ('pdf', ?, 'queued', 1)",
    )
    .bind(Json(serde_json::json!({"document_id": document_id})))
    .execute(&mut *tx)
    .await?;
    let job_id = job.last_insert_id();
    sqlx::query(
        "INSERT INTO documents (id, source, title, status, ingest_job_id, file_path, original_filename)
         VALUES (?, 'pdf', ?, 'pending', ?, ?, ?)",
    )
    .bind(document_id)
    .bind(original_filename.unwrap_or("Uploaded PDF"))
    .bind(job_id)
    .bind(file_path)
    .bind(original_filename)
    .execute(tx)
    .await?;
    Ok(job_id)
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
    let updated = sqlx::query("UPDATE documents SET summary = ? WHERE id = ? AND source = 'pdf'")
        .bind(&summary.document_summary)
        .bind(summary.document_id)
        .execute(&mut *tx)
        .await?;
    if updated.rows_affected() == 0 {
        return Err(sqlx::Error::RowNotFound);
    }
    sqlx::query("DELETE FROM section_summaries WHERE document_id = ?")
        .bind(summary.document_id)
        .execute(&mut *tx)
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
            .execute(&mut *tx)
            .await?;
    }
    tx.commit().await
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
