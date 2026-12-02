pub mod config;
pub mod db;
mod routes;

use std::sync::Arc;

use sqlx::MySqlPool;

use config::Config;

pub use routes::app;

#[derive(Clone)]
pub struct AppState {
    pub pool: MySqlPool,
    pub config: Arc<Config>,
}
