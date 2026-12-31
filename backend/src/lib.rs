mod admin;
mod answer;
pub mod audit;
mod auth;
pub mod config;
pub mod db;
pub mod error;
pub mod history;
pub mod identity;
mod imports;
pub mod pdf_ingest;
pub mod pdf_upload;
pub mod python;
mod routes;
mod search;

use std::sync::Arc;

use sqlx::MySqlPool;

use config::Config;

pub use routes::{app, app_with_uploads};

#[derive(Clone)]
pub struct AppState {
    pub pool: MySqlPool,
    pub python: python::PythonClient,
    pub config: Arc<Config>,
}
