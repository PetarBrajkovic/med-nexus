use axum::{
    Json, Router,
    extract::State,
    routing::{get, post},
};
use serde::Serialize;
use tower_http::{
    services::ServeDir,
    trace::{DefaultMakeSpan, DefaultOnResponse, TraceLayer},
};
use tracing::Level;

use crate::{AppState, db, error::AppError, imports};

#[derive(Serialize)]
struct HealthResponse {
    status: &'static str,
    db: bool,
    ai: bool,
}

pub fn app(state: AppState) -> Router {
    let static_dir = state.config.static_dir.clone();

    let trace_layer = TraceLayer::new_for_http()
        .make_span_with(DefaultMakeSpan::new().level(Level::INFO))
        .on_response(DefaultOnResponse::new().level(Level::INFO));

    let api = Router::new()
        .route("/health", get(health))
        .route("/imports/pubmed", post(imports::pubmed))
        .route("/imports/{id}", get(imports::status))
        .route("/imports/{id}/retry", post(imports::retry))
        .method_not_allowed_fallback(method_not_allowed)
        .fallback(api_not_found);

    Router::new()
        .nest("/api", api)
        .fallback_service(ServeDir::new(static_dir))
        .layer(trace_layer)
        .with_state(state)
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
