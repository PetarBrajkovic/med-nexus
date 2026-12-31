use axum::{
    Json,
    extract::{Query, State, rejection::QueryRejection},
};
use chrono::{DateTime, Utc};
use serde::Serialize;
use serde_json::{Value, json};
use sqlx::{MySqlExecutor, MySqlPool};
use uuid::Uuid;

use crate::{AppState, auth::Admin, error::AppError, routes::Paging};

pub enum Event<'a> {
    Registered {
        actor: u64,
    },
    LoggedIn {
        actor: u64,
    },
    LoginFailed {
        email: &'a str,
    },
    LoggedOut {
        actor: u64,
    },
    PubmedImported {
        actor: u64,
        job_id: u64,
    },
    PdfUploaded {
        actor: u64,
        document_id: Uuid,
    },
    QuestionAsked {
        actor: u64,
        document_ids: &'a [Uuid],
    },
    UserPromoted {
        actor: u64,
        user_id: u64,
    },
    DocumentDeleted {
        actor: u64,
        document_id: Uuid,
    },
    HistoryDeleted {
        actor: u64,
        history_id: u64,
    },
}

#[derive(sqlx::FromRow)]
pub struct Entry {
    pub id: u64,
    pub actor_user_id: Option<u64>,
    pub action: String,
    pub target_type: Option<String>,
    pub target_id: Option<String>,
    pub details: Value,
    pub created_at: DateTime<Utc>,
}

pub struct Page {
    pub items: Vec<Entry>,
    pub has_more: bool,
}

#[derive(Debug, thiserror::Error)]
pub enum AuditError {
    #[error("Page must be positive and page size must be between 1 and 100")]
    InvalidPaging,
    #[error("Audit database operation failed")]
    Database,
}

impl From<sqlx::Error> for AuditError {
    fn from(_: sqlx::Error) -> Self {
        Self::Database
    }
}

pub async fn append<'e>(
    executor: impl MySqlExecutor<'e>,
    event: Event<'_>,
) -> Result<(), AuditError> {
    let empty = json!({});
    let (actor, action, target, details) = match event {
        Event::Registered { actor } => (Some(actor), "registered", None, empty),
        Event::LoggedIn { actor } => (Some(actor), "logged_in", None, empty),
        Event::LoginFailed { email } => (None, "login_failed", None, json!({ "email": email })),
        Event::LoggedOut { actor } => (Some(actor), "logged_out", None, empty),
        Event::PubmedImported { actor, job_id } => (
            Some(actor),
            "pubmed_imported",
            Some(("ingest_job", job_id.to_string())),
            empty,
        ),
        Event::PdfUploaded { actor, document_id } => (
            Some(actor),
            "pdf_uploaded",
            Some(("document", document_id.to_string())),
            empty,
        ),
        Event::QuestionAsked {
            actor,
            document_ids,
        } => (
            Some(actor),
            "question_asked",
            None,
            json!({ "document_ids": document_ids }),
        ),
        Event::UserPromoted { actor, user_id } => (
            Some(actor),
            "user_promoted",
            Some(("user", user_id.to_string())),
            empty,
        ),
        Event::DocumentDeleted { actor, document_id } => (
            Some(actor),
            "document_deleted",
            Some(("document", document_id.to_string())),
            empty,
        ),
        Event::HistoryDeleted { actor, history_id } => (
            Some(actor),
            "history_deleted",
            Some(("search_history", history_id.to_string())),
            empty,
        ),
    };
    let (target_type, target_id) = match target {
        Some((kind, id)) => (Some(kind), Some(id)),
        None => (None, None),
    };
    sqlx::query(
        "INSERT INTO audit_log (actor_user_id, action, target_type, target_id, details)
         VALUES (?, ?, ?, ?, ?)",
    )
    .bind(actor)
    .bind(action)
    .bind(target_type)
    .bind(target_id)
    .bind(details)
    .execute(executor)
    .await?;
    Ok(())
}

pub async fn list(pool: &MySqlPool, page: u32, page_size: u32) -> Result<Page, AuditError> {
    if page == 0 || !(1..=100).contains(&page_size) {
        return Err(AuditError::InvalidPaging);
    }
    let offset = u64::from(page - 1) * u64::from(page_size);
    let mut items = sqlx::query_as(
        "SELECT id, actor_user_id, action, target_type, target_id, details, created_at
         FROM audit_log ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
    )
    .bind(page_size + 1)
    .bind(offset)
    .fetch_all(pool)
    .await?;
    let page_size = page_size as usize;
    let has_more = items.len() > page_size;
    items.truncate(page_size);
    Ok(Page { items, has_more })
}

#[derive(Serialize)]
struct AuditItem {
    id: String,
    action: String,
    actor_user_id: Option<String>,
    target_type: Option<String>,
    target_id: Option<String>,
    created_at: DateTime<Utc>,
}

#[derive(Serialize)]
pub(crate) struct AuditPage {
    items: Vec<AuditItem>,
    has_more: bool,
}

pub(crate) async fn page(
    Admin(_): Admin,
    State(state): State<AppState>,
    query: Result<Query<Paging>, QueryRejection>,
) -> Result<Json<AuditPage>, AppError> {
    let (page, page_size) = Paging::resolve(query)?;
    let Page { items, has_more } = list(&state.pool, page, page_size).await?;
    Ok(Json(AuditPage {
        items: items
            .into_iter()
            .map(|entry| AuditItem {
                id: entry.id.to_string(),
                action: entry.action,
                actor_user_id: entry.actor_user_id.map(|id| id.to_string()),
                target_type: entry.target_type,
                target_id: entry.target_id,
                created_at: entry.created_at,
            })
            .collect(),
        has_more,
    }))
}
