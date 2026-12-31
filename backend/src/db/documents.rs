use std::collections::HashMap;

use serde::Serialize;
use sqlx::{MySql, MySqlPool, Type, mysql::MySqlTypeInfo, types::Json};
use uuid::Uuid;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, sqlx::Encode, sqlx::Decode)]
#[serde(rename_all = "lowercase")]
#[sqlx(rename_all = "lowercase")]
pub enum Source {
    Pubmed,
    Pdf,
}

impl Type<MySql> for Source {
    fn type_info() -> MySqlTypeInfo {
        <str as Type<MySql>>::type_info()
    }

    fn compatible(ty: &MySqlTypeInfo) -> bool {
        <str as Type<MySql>>::compatible(ty)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, sqlx::Type)]
#[sqlx(rename_all = "lowercase")]
pub enum DocumentStatus {
    Pending,
    Indexed,
    Failed,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NewPubmedDocument {
    pub ingest_job_id: Option<u64>,
    pub pmid: String,
    pub title: String,
    pub journal: Option<String>,
    pub year: Option<u16>,
    pub authors: Vec<String>,
    pub mesh_terms: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Document {
    pub id: Uuid,
    pub source: Source,
    pub title: String,
    pub status: DocumentStatus,
    pub error: Option<String>,
    pub pmid: Option<String>,
    pub journal: Option<String>,
    pub year: Option<u16>,
    pub authors: Vec<String>,
    pub mesh_terms: Vec<String>,
}

struct DocumentRow {
    id: Uuid,
    source: Source,
    title: String,
    status: DocumentStatus,
    error: Option<String>,
    pmid: Option<String>,
    journal: Option<String>,
    year: Option<u16>,
    authors: Option<Json<Vec<String>>>,
    mesh_terms: Option<Json<Vec<String>>>,
}

impl From<DocumentRow> for Document {
    fn from(row: DocumentRow) -> Self {
        Document {
            id: row.id,
            source: row.source,
            title: row.title,
            status: row.status,
            error: row.error,
            pmid: row.pmid,
            journal: row.journal,
            year: row.year,
            authors: row.authors.map(|j| j.0).unwrap_or_default(),
            mesh_terms: row.mesh_terms.map(|j| j.0).unwrap_or_default(),
        }
    }
}

pub async fn insert_pending_pubmed(
    pool: &MySqlPool,
    doc: &NewPubmedDocument,
) -> Result<Uuid, sqlx::Error> {
    let id = Uuid::new_v4();
    sqlx::query!(
        "INSERT INTO documents (id, source, title, status, pmid, journal, year, authors, mesh_terms, ingest_job_id)
         VALUES (?, 'pubmed', ?, 'pending', ?, ?, ?, ?, ?, ?)",
        id,
        doc.title,
        doc.pmid,
        doc.journal,
        doc.year,
        Json(&doc.authors),
        Json(&doc.mesh_terms),
        doc.ingest_job_id,
    )
    .execute(pool)
    .await?;
    Ok(id)
}

pub async fn find_by_id(pool: &MySqlPool, id: Uuid) -> Result<Option<Document>, sqlx::Error> {
    let row = sqlx::query_as!(
        DocumentRow,
        r#"SELECT id AS "id: Uuid", source AS "source: Source", title,
                  status AS "status: DocumentStatus", error, pmid, journal, year,
                  authors AS "authors: Json<Vec<String>>",
                  mesh_terms AS "mesh_terms: Json<Vec<String>>"
           FROM documents WHERE id = ?"#,
        id,
    )
    .fetch_optional(pool)
    .await?;
    Ok(row.map(Document::from))
}

pub async fn find_by_pmid(pool: &MySqlPool, pmid: &str) -> Result<Option<Document>, sqlx::Error> {
    let row = sqlx::query_as!(
        DocumentRow,
        r#"SELECT id AS "id: Uuid", source AS "source: Source", title,
                  status AS "status: DocumentStatus", error, pmid, journal, year,
                  authors AS "authors: Json<Vec<String>>",
                  mesh_terms AS "mesh_terms: Json<Vec<String>>"
           FROM documents WHERE pmid = ?"#,
        pmid,
    )
    .fetch_optional(pool)
    .await?;
    Ok(row.map(Document::from))
}

pub async fn mark_indexed(pool: &MySqlPool, id: Uuid) -> Result<(), sqlx::Error> {
    let result = sqlx::query!(
        "UPDATE documents SET status = 'indexed', error = NULL WHERE id = ?",
        id,
    )
    .execute(pool)
    .await?;
    require_one_row(result.rows_affected())
}

pub async fn mark_failed(pool: &MySqlPool, id: Uuid, error: &str) -> Result<(), sqlx::Error> {
    let result = sqlx::query!(
        "UPDATE documents SET status = 'failed', error = ? WHERE id = ?",
        error,
        id,
    )
    .execute(pool)
    .await?;
    require_one_row(result.rows_affected())
}

fn require_one_row(rows_affected: u64) -> Result<(), sqlx::Error> {
    match rows_affected {
        0 => Err(sqlx::Error::RowNotFound),
        _ => Ok(()),
    }
}

#[derive(sqlx::FromRow)]
pub(crate) struct PubmedRow {
    pub id: Uuid,
    pub pmid: String,
    pub indexed: bool,
    pub deleting: bool,
}

pub(crate) async fn existing_pubmed(
    pool: &MySqlPool,
    pmids: &[String],
) -> Result<Vec<PubmedRow>, sqlx::Error> {
    let mut query = sqlx::QueryBuilder::new(
        "SELECT id, pmid, status = 'indexed' AS indexed, deleting
         FROM documents WHERE pmid IN (",
    );
    let mut list = query.separated(", ");
    for pmid in pmids {
        list.push_bind(pmid);
    }
    query.push(")").build_query_as().fetch_all(pool).await
}

pub(crate) async fn job_documents(
    pool: &MySqlPool,
    job_id: u64,
) -> Result<Vec<PubmedRow>, sqlx::Error> {
    sqlx::query_as(
        "SELECT id, pmid, status = 'indexed' AS indexed, deleting FROM documents
         WHERE ingest_job_id = ? AND source = 'pubmed' AND pmid IS NOT NULL AND NOT deleting
         ORDER BY pmid",
    )
    .bind(job_id)
    .fetch_all(pool)
    .await
}

pub(crate) async fn reuse_pubmed(
    pool: &MySqlPool,
    id: Uuid,
    doc: &NewPubmedDocument,
) -> Result<(), sqlx::Error> {
    let result = sqlx::query!(
        "UPDATE documents SET status = 'pending', error = NULL, ingest_job_id = ?,
                title = ?, journal = ?, year = ?, authors = ?, mesh_terms = ?
         WHERE id = ? AND status <> 'indexed'",
        doc.ingest_job_id,
        doc.title,
        doc.journal,
        doc.year,
        Json(&doc.authors),
        Json(&doc.mesh_terms),
        id,
    )
    .execute(pool)
    .await?;
    require_one_row(result.rows_affected())
}

pub(crate) async fn fail_pubmed(
    pool: &MySqlPool,
    id: Uuid,
    job_id: u64,
    error: &str,
) -> Result<(), sqlx::Error> {
    let result = sqlx::query!(
        "UPDATE documents SET status = 'failed', error = ?, ingest_job_id = ?
         WHERE id = ? AND status <> 'indexed'",
        error,
        job_id,
        id,
    )
    .execute(pool)
    .await?;
    require_one_row(result.rows_affected())
}

#[derive(sqlx::FromRow)]
pub(crate) struct EvidenceMetadata {
    pub id: Uuid,
    pub title: String,
    pub pmid: Option<String>,
    pub journal: Option<String>,
    pub year: Option<u16>,
}

impl EvidenceMetadata {
    pub(crate) fn pubmed_url(&self) -> Option<String> {
        self.pmid
            .as_ref()
            .map(|pmid| format!("https://pubmed.ncbi.nlm.nih.gov/{pmid}/"))
    }
}

pub(crate) async fn evidence_metadata(
    pool: &MySqlPool,
    ids: &[Uuid],
) -> Result<HashMap<Uuid, EvidenceMetadata>, sqlx::Error> {
    if ids.is_empty() {
        return Ok(HashMap::new());
    }
    let mut query = sqlx::QueryBuilder::new(
        "SELECT id, title, pmid, journal, year FROM documents WHERE id IN (",
    );
    let mut list = query.separated(", ");
    for id in ids {
        list.push_bind(id);
    }
    let rows = query
        .push(")")
        .build_query_as::<EvidenceMetadata>()
        .fetch_all(pool)
        .await?;
    Ok(rows.into_iter().map(|doc| (doc.id, doc)).collect())
}

#[derive(Serialize, sqlx::FromRow)]
pub(crate) struct DocumentListing {
    id: Uuid,
    title: String,
    source: Source,
}

pub(crate) async fn list(pool: &MySqlPool) -> Result<Vec<DocumentListing>, sqlx::Error> {
    sqlx::query_as("SELECT id, title, source FROM documents ORDER BY id")
        .fetch_all(pool)
        .await
}

pub(crate) async fn source(pool: &MySqlPool, id: Uuid) -> Result<Option<Source>, sqlx::Error> {
    sqlx::query_scalar("SELECT source FROM documents WHERE id = ?")
        .bind(id)
        .fetch_optional(pool)
        .await
}

pub(crate) enum Deletion {
    Missing,
    Busy,
    Ready { file_path: Option<String> },
}

pub(crate) async fn begin_deletion(pool: &MySqlPool, id: Uuid) -> Result<Deletion, sqlx::Error> {
    let mut tx = pool.begin().await?;
    let status: Option<String> = sqlx::query_scalar(
        "SELECT CAST(status AS CHAR) FROM ingest_jobs
         WHERE id = (SELECT ingest_job_id FROM documents WHERE id = ?) FOR UPDATE",
    )
    .bind(id)
    .fetch_optional(&mut *tx)
    .await?;
    let target: Option<(Option<String>, bool)> =
        sqlx::query_as("SELECT file_path, deleting FROM documents WHERE id = ? FOR UPDATE")
            .bind(id)
            .fetch_optional(&mut *tx)
            .await?;
    let Some((file_path, deleting)) = target else {
        return Ok(Deletion::Missing);
    };
    if !deleting && matches!(status.as_deref(), Some("queued" | "running")) {
        return Ok(Deletion::Busy);
    }
    if !deleting {
        sqlx::query("UPDATE documents SET deleting = TRUE WHERE id = ?")
            .bind(id)
            .execute(&mut *tx)
            .await?;
    }
    tx.commit().await?;
    Ok(Deletion::Ready { file_path })
}

pub(crate) async fn finish_deletion(
    conn: &mut sqlx::MySqlConnection,
    id: Uuid,
) -> Result<bool, sqlx::Error> {
    let deleted = sqlx::query("DELETE FROM documents WHERE id = ? AND deleting")
        .bind(id)
        .execute(conn)
        .await?;
    Ok(deleted.rows_affected() != 0)
}
