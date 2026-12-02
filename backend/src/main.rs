use std::{collections::HashMap, env};

use backend::{app, config::load_config};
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

    let listener = TcpListener::bind(config.bind_address).await?;
    info!("listening on: {}", listener.local_addr()?);
    info!("serving frontend from: {}", config.static_dir.display());

    axum::serve(listener, app(config.static_dir)).await?;
    Ok(())
}

fn init_tracing() {
    let env_filter = EnvFilter::builder()
        .with_default_directive(LevelFilter::INFO.into())
        .from_env_lossy();
    tracing_subscriber::fmt().with_env_filter(env_filter).init();
}
