use std::path::PathBuf;

use axum::{
    Json, Router,
    extract::State,
    middleware,
    routing::{any, get, post},
};
use serde::Serialize;
use time::Duration;
use tower_http::{
    services::{ServeDir, ServeFile},
    trace::{DefaultMakeSpan, DefaultOnResponse, TraceLayer},
};
use tower_sessions::{Expiry, SessionManagerLayer, cookie::SameSite};
use tracing::Level;

use crate::{AppState, answer, auth, db, error::AppError, imports, pdf_ingest, pdf_upload, search};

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

    let sessions = SessionManagerLayer::new(db::sessions::MysqlSessions(state.pool.clone()))
        .with_name("mednexus_session")
        .with_path("/api")
        .with_http_only(true)
        .with_same_site(SameSite::Lax)
        .with_secure(
            state
                .config
                .trusted_origins
                .iter()
                .all(|origin| origin.starts_with("https://")),
        )
        .with_expiry(Expiry::OnInactivity(Duration::hours(8)))
        .with_always_save(true);
    let upload = pdf_upload::router(uploads);
    let api = Router::new()
        .route("/login", post(auth::login))
        .route("/logout", post(auth::logout))
        .route("/me", get(auth::me))
        .route("/search", post(search::search))
        .route("/answer", post(answer::answer))
        .route("/imports/pubmed", post(imports::pubmed))
        .route("/imports/{id}", get(imports::status))
        .route("/imports/{id}/retry", post(imports::retry))
        .route("/documents/{id}/summary", get(pdf_ingest::summary))
        .merge(upload)
        .route_layer(sessions)
        .route("/register", post(auth::register))
        .route_layer(middleware::from_fn_with_state(
            state.config.clone(),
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
