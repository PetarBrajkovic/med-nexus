use axum::{
    Json,
    extract::{Path, Query, State, rejection::QueryRejection},
    http::StatusCode,
    response::{IntoResponse, Response},
};
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::{MySqlPool, types::Json as DbJson};

use crate::{AppState, auth::SignedIn, error::AppError};

pub enum HistoryKind {
    Search,
    Answer,
}

pub async fn append(
    pool: &MySqlPool,
    user_id: u64,
    kind: HistoryKind,
    question: &str,
    abstained: bool,
    response: &Value,
) -> Result<String, sqlx::Error> {
    let kind = match kind {
        HistoryKind::Search => "search",
        HistoryKind::Answer => "answer",
    };
    let inserted = sqlx::query(
        "INSERT INTO search_history (user_id, kind, question, abstained, response)
         VALUES (?, ?, ?, ?, ?)",
    )
    .bind(user_id)
    .bind(kind)
    .bind(question)
    .bind(abstained)
    .bind(DbJson(response))
    .execute(pool)
    .await?;
    Ok(inserted.last_insert_id().to_string())
}

#[derive(Deserialize)]
pub(crate) struct Paging {
    page: Option<u32>,
    page_size: Option<u32>,
}

#[derive(Serialize, sqlx::FromRow)]
struct HistoryItem {
    id: String,
    kind: String,
    question: String,
    abstained: bool,
    created_at: DateTime<Utc>,
}

#[derive(Serialize)]
struct HistoryPage {
    items: Vec<HistoryItem>,
    has_more: bool,
}

#[derive(Serialize, sqlx::FromRow)]
pub(crate) struct HistoryDetail {
    #[serde(flatten)]
    #[sqlx(flatten)]
    item: HistoryItem,
    response: DbJson<Value>,
}

pub(crate) async fn list(
    SignedIn(user): SignedIn,
    State(state): State<AppState>,
    query: Result<Query<Paging>, QueryRejection>,
) -> Result<Response, AppError> {
    let paging = query.ok().and_then(|Query(paging)| {
        let page = paging.page.unwrap_or(1);
        let page_size = paging.page_size.unwrap_or(20);
        (page > 0 && (1..=100).contains(&page_size)).then_some((page, page_size))
    });
    let Some((page, page_size)) = paging else {
        return Ok((
            StatusCode::BAD_REQUEST,
            Json(json!({"error": {"code": "bad_request", "message": "Invalid paging."}})),
        )
            .into_response());
    };

    let offset = u64::from(page - 1) * u64::from(page_size);
    let mut items = sqlx::query_as::<_, HistoryItem>(
        "SELECT CAST(id AS CHAR) AS id, kind, question, abstained, created_at
         FROM search_history WHERE user_id = ?
         ORDER BY created_at DESC, search_history.id DESC LIMIT ? OFFSET ?",
    )
    .bind(user.id)
    .bind(page_size + 1)
    .bind(offset)
    .fetch_all(&state.pool)
    .await?;
    let has_more = items.len() > page_size as usize;
    items.truncate(page_size as usize);
    Ok(Json(HistoryPage { items, has_more }).into_response())
}

pub(crate) async fn get(
    SignedIn(user): SignedIn,
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<HistoryDetail>, AppError> {
    let id = id.parse::<u64>().map_err(|_| AppError::NotFound)?;
    let detail = sqlx::query_as(
        "SELECT CAST(id AS CHAR) AS id, kind, question, abstained, created_at, response
         FROM search_history WHERE user_id = ? AND id = ?",
    )
    .bind(user.id)
    .bind(id)
    .fetch_optional(&state.pool)
    .await?
    .ok_or(AppError::NotFound)?;
    Ok(Json(detail))
}

pub(crate) async fn delete(
    SignedIn(user): SignedIn,
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<StatusCode, AppError> {
    let id = id.parse::<u64>().map_err(|_| AppError::NotFound)?;
    let deleted = sqlx::query("DELETE FROM search_history WHERE user_id = ? AND id = ?")
        .bind(user.id)
        .bind(id)
        .execute(&state.pool)
        .await?;
    if deleted.rows_affected() == 0 {
        return Err(AppError::NotFound);
    }
    Ok(StatusCode::NO_CONTENT)
}
