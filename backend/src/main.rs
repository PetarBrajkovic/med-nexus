use std::{collections::HashMap, env, sync::Arc};

use anyhow::Context;
use backend::{
    AppState, app,
    config::{load_admin_seed, load_config},
    db, identity, pdf_ingest,
    python::PythonClient,
};
use dotenvy::dotenv;
use tokio::net::TcpListener;
use tracing::info;
use tracing_subscriber::filter::{EnvFilter, LevelFilter};

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    dotenv().ok();
    init_tracing();

    let vars: HashMap<String, String> = env::vars().collect();
    let config = load_config(&vars)?;
    let admin_seed = load_admin_seed(&vars)?;

    let python =
        PythonClient::new(&config.python_url).context("invalid Python client configuration")?;
    let pool = db::connect(&config.database_url)
        .await
        .context("could not connect to MySQL (check DATABASE_URL and that MySQL is running)")?;
    db::migrate(&pool)
        .await
        .context("could not apply database migrations")?;
    info!("database connected and migrated");

    identity::seed_admin(&pool, admin_seed)
        .await
        .context("could not seed the first admin")?;
    let listener = TcpListener::bind(config.bind_address)
        .await
        .context("could not bind API listener")?;
    let interrupted = db::interrupt_running(&pool)
        .await
        .context("could not recover running ingest jobs")?;
    info!(interrupted, "marked running ingest jobs interrupted");
    info!("listening on: {}", listener.local_addr()?);
    info!("serving frontend from: {}", config.static_dir.display());

    let state = AppState {
        pool,
        python,
        config: Arc::new(config),
    };
    let worker = tokio::spawn(pdf_ingest::run_worker(state.clone()));
    let result = axum::serve(listener, app(state)).await;
    worker.abort();
    result?;
    Ok(())
}

fn init_tracing() {
    let env_filter = EnvFilter::builder()
        .with_default_directive(LevelFilter::INFO.into())
        .from_env_lossy();
    tracing_subscriber::fmt().with_env_filter(env_filter).init();
}
