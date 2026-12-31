use std::path::PathBuf;

use axum::{
    Json, Router,
    extract::{Query, State, rejection::QueryRejection},
    middleware,
    routing::{any, get, post},
};
use serde::{Deserialize, Serialize};
use tower_http::{
    services::{ServeDir, ServeFile},
    trace::{DefaultMakeSpan, DefaultOnResponse, TraceLayer},
};
use tracing::Level;

use crate::{
    AppState, admin, answer, audit, auth, db, error::AppError, history, imports, pdf_ingest,
    pdf_upload, search,
};

#[derive(Serialize)]
struct HealthResponse {
    status: &'static str,
    db: bool,
    ai: bool,
}

pub fn app(state: AppState) -> Router {
    app_with_uploads(state, PathBuf::from(pdf_upload::UPLOADS_DIR))
}

pub fn app_with_uploads(state: AppState, uploads: PathBuf) -> Router {
    let static_dir = state.config.static_dir.clone();

    let trace_layer = TraceLayer::new_for_http()
        .make_span_with(DefaultMakeSpan::new().level(Level::INFO))
        .on_response(DefaultOnResponse::new().level(Level::INFO));

    let upload = pdf_upload::router(uploads.clone());
    let api = Router::new()
        .route("/login", post(auth::login))
        .route("/logout", post(auth::logout))
        .route("/me", get(auth::me))
        .route("/search", post(search::search))
        .route("/answer", post(answer::answer))
        .route("/history", get(history::list))
        .route("/audit", get(audit::page))
        .route("/history/{id}", get(history::get).delete(history::delete))
        .route("/imports/pubmed", post(imports::pubmed))
        .route("/imports/{id}", get(imports::status))
        .route("/imports/{id}/retry", post(imports::retry))
        .route("/documents/{id}/summary", get(pdf_ingest::summary))
        .merge(upload)
        .merge(admin::router(uploads))
        .route_layer(auth::session_layer(&state))
        .route("/register", post(auth::register))
        .route_layer(middleware::from_fn_with_state(
            state.clone(),
            auth::browser_api,
        ))
        .route("/health", get(health))
        .fallback(api_not_found)
        .with_state(state)
        .method_not_allowed_fallback(method_not_allowed);

    Router::new()
        .nest("/api", api)
        .route("/api/", any(api_not_found))
        .fallback_service(
            ServeDir::new(&static_dir).fallback(ServeFile::new(static_dir.join("index.html"))),
        )
        .layer(trace_layer)
}

async fn health(State(state): State<AppState>) -> Json<HealthResponse> {
    let (db, ai) = tokio::join!(db::ping(&state.pool), state.python.health());
    let ai = match ai {
        Ok(health) => health.status == "ok",
        Err(error) => {
            tracing::warn!(?error, "Python health check failed");
            false
        }
    };
    Json(HealthResponse {
        status: "ok",
        db,
        ai,
    })
}

async fn api_not_found() -> AppError {
    AppError::NotFound
}

async fn method_not_allowed() -> AppError {
    AppError::MethodNotAllowed
}

#[derive(Deserialize)]
pub(crate) struct Paging {
    page: Option<u32>,
    page_size: Option<u32>,
}

impl Paging {
    pub(crate) fn resolve(
        query: Result<Query<Self>, QueryRejection>,
    ) -> Result<(u32, u32), AppError> {
        let Query(paging) = query.map_err(|_| AppError::InvalidPaging)?;
        let page = paging.page.unwrap_or(1);
        let page_size = paging.page_size.unwrap_or(20);
        if page == 0 || !(1..=100).contains(&page_size) {
            return Err(AppError::InvalidPaging);
        }
        Ok((page, page_size))
    }
}
