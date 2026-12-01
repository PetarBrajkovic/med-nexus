use axum::{Json, Router, http::StatusCode, routing::get};
use dotenvy::dotenv;
use std::{
    collections::HashMap,
    env,
    net::{AddrParseError, SocketAddr},
    path::PathBuf,
};
use tower_http::services::ServeDir;
use tower_http::trace::{DefaultMakeSpan, DefaultOnResponse, TraceLayer};
use tracing::{Level, info};
use tracing_subscriber::filter::{EnvFilter, LevelFilter};

#[allow(dead_code)]
#[derive(Debug)]
// used later when we input the DB and Python server
struct Config {
    database_url: String,
    python_url: String,
    bind_address: SocketAddr,
    static_dir: PathBuf,
}

const DEFAULT_STATIC_DIR: &str = "../frontend/dist";

#[derive(serde::Serialize)]
struct HealthResponse {
    status: &'static str,
}

#[derive(Debug, thiserror::Error)]
enum ConfigError {
    #[error("missing or empty {key} from the environment variables")]
    Missing { key: String },
    #[error("the {key} is invalid due to: {reason}")]
    Invalid { key: String, reason: String },
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    dotenv().ok();

    let env_filter = EnvFilter::builder()
        .with_default_directive(LevelFilter::INFO.into())
        .from_env_lossy();
    tracing_subscriber::fmt().with_env_filter(env_filter).init();

    let vars: HashMap<String, String> = env::vars().collect();
    let config = load_config(&vars)?;

    let listener = tokio::net::TcpListener::bind(config.bind_address).await?;
    info!("listening on: {}", listener.local_addr()?);

    info!("serving frontend from: {}", config.static_dir.display());

    axum::serve(listener, app(config.static_dir)).await?;
    Ok(())
}

fn app(static_dir: PathBuf) -> Router {
    let trace_layer = TraceLayer::new_for_http()
        .make_span_with(DefaultMakeSpan::new().level(Level::INFO))
        .on_response(DefaultOnResponse::new().level(Level::INFO));

    let api = Router::new()
        .route("/health", get(health))
        .fallback(fallback);

    Router::new()
        .nest("/api", api)
        .fallback_service(ServeDir::new(static_dir))
        .layer(trace_layer)
}

async fn fallback() -> (StatusCode, &'static str) {
    (StatusCode::NOT_FOUND, "Not Found")
}

async fn health() -> Json<HealthResponse> {
    let response = HealthResponse { status: "ok" };
    Json(response)
}

fn load_config(map: &HashMap<String, String>) -> Result<Config, ConfigError> {
    let database_url = read_env(map, "DATABASE_URL")?;
    let python_url = read_env(map, "PYTHON_URL")?;

    let bind_address_raw = read_env(map, "BIND_ADDR")?;
    let bind_address: SocketAddr =
        bind_address_raw
            .parse()
            .map_err(|e: AddrParseError| ConfigError::Invalid {
                reason: e.to_string(),
                key: (String::from("BIND_ADDR")),
            })?;

    // Optional: unlike the other keys, a missing STATIC_DIR falls back to the default.
    let static_dir = read_env(map, "STATIC_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from(DEFAULT_STATIC_DIR));

    Ok(Config {
        database_url,
        python_url,
        bind_address,
        static_dir,
    })
}

fn read_env(vars: &HashMap<String, String>, key: &str) -> Result<String, ConfigError> {
    vars.get(key)
        .filter(|value| !value.trim().is_empty())
        .cloned()
        .ok_or_else(|| ConfigError::Missing {
            key: String::from(key),
        })
}

#[cfg(test)]
mod tests {
    use std::fs;

    use super::*;
    use axum::{
        body::Body,
        body::to_bytes,
        http::{Request, StatusCode, header::CONTENT_TYPE},
        response::Response,
    };
    use tempfile::TempDir;
    use tower::ServiceExt;

    const INDEX: &str = "<h1>hi</h1>";

    /// A throwaway frontend folder: index.html, a stylesheet, and an
    /// `api/` folder that must never be reachable over HTTP.
    /// Each test gets its own; it is deleted when the TempDir drops.
    fn static_site() -> TempDir {
        let dir = TempDir::new().unwrap();
        fs::write(dir.path().join("index.html"), INDEX).unwrap();
        fs::write(dir.path().join("style.css"), "h1 { color: red }").unwrap();
        fs::create_dir(dir.path().join("api")).unwrap();
        fs::write(dir.path().join("api").join("secret.txt"), "leak").unwrap();
        dir
    }

    async fn get(static_dir: PathBuf, uri: &str) -> Response {
        let req = Request::builder().uri(uri).body(Body::empty()).unwrap();
        app(static_dir).oneshot(req).await.unwrap()
    }

    async fn body_text(res: Response) -> String {
        let bytes = to_bytes(res.into_body(), usize::MAX).await.unwrap();
        String::from_utf8(bytes.to_vec()).unwrap()
    }

    #[tokio::test]
    async fn root_serves_index_html() {
        let site = static_site();
        let res = get(site.path().into(), "/").await;

        assert_eq!(res.status(), StatusCode::OK);
        assert_eq!(res.headers()[CONTENT_TYPE], "text/html");
        assert_eq!(body_text(res).await, INDEX);
    }

    #[tokio::test]
    async fn static_files_get_their_content_type() {
        let site = static_site();
        let res = get(site.path().into(), "/style.css").await;

        assert_eq!(res.status(), StatusCode::OK);
        assert_eq!(res.headers()[CONTENT_TYPE], "text/css");
    }

    #[tokio::test]
    async fn unknown_api_path_is_404_not_index() {
        let site = static_site();
        let res = get(site.path().into(), "/api/nope").await;

        assert_eq!(res.status(), StatusCode::NOT_FOUND);
        assert_ne!(body_text(res).await, INDEX);
    }

    #[tokio::test]
    async fn api_prefix_never_reads_from_disk() {
        // static_dir/api/secret.txt exists, but /api/* belongs to the API router.
        let site = static_site();
        let res = get(site.path().into(), "/api/secret.txt").await;

        assert_eq!(res.status(), StatusCode::NOT_FOUND);
        assert_ne!(body_text(res).await, "leak");
    }

    #[test]
    fn static_dir_defaults_when_unset() {
        let config = load_config(&fill_map()).unwrap();
        assert_eq!(config.static_dir, PathBuf::from(DEFAULT_STATIC_DIR));
    }

    #[test]
    fn static_dir_can_be_overridden() {
        let mut vars = fill_map();
        vars.insert("STATIC_DIR".to_string(), "C:/somewhere/dist".to_string());

        let config = load_config(&vars).unwrap();
        assert_eq!(config.static_dir, PathBuf::from("C:/somewhere/dist"));
    }

    #[test]
    fn loads_when_all_present() {
        let vars = fill_map();

        let config_param = load_config(&vars).unwrap();
        assert_eq!(config_param.database_url, "mysql://x");
    }

    #[test]
    fn fails_when_one_missing() {
        let mut vars = fill_map();
        vars.remove("PYTHON_URL");

        let result = load_config(&vars);
        assert!(matches!(result, Err(ConfigError::Missing { key }) if key == "PYTHON_URL"));
    }

    #[test]
    fn fails_when_bind_addr_malformed() {
        let mut vars = fill_map();
        vars.insert(String::from("BIND_ADDR"), String::from("nestotamo"));

        let result = load_config(&vars);
        assert!(matches!(result, Err(ConfigError::Invalid { key, .. }) if key == "BIND_ADDR"));
    }

    #[test]
    fn fails_when_one_is_empty() {
        let mut vars = fill_map();
        vars.insert(String::from("PYTHON_URL"), String::from("  "));

        let result = load_config(&vars);
        assert!(matches!(result, Err(ConfigError::Missing { key, .. }) if key == "PYTHON_URL"));
    }

    fn fill_map() -> HashMap<String, String> {
        let mut vars = HashMap::new();
        vars.insert("DATABASE_URL".to_string(), "mysql://x".to_string());
        vars.insert(
            "PYTHON_URL".to_string(),
            "http://127.0.0.1:8000".to_string(),
        );
        vars.insert("BIND_ADDR".to_string(), "127.0.0.1:3000".to_string());
        vars
    }

    #[tokio::test]
    async fn router_path_not_found() {
        let req = Request::builder()
            .method("GET")
            .uri("/nesto_tamo/ne_postoji")
            .body(Body::empty())
            .unwrap();

        let res = app(random_path()).oneshot(req).await.unwrap();
        assert_eq!(res.status(), StatusCode::NOT_FOUND);
    }

    #[tokio::test]
    async fn health_returns_ok() {
        let req = Request::builder()
            .method("GET")
            .uri("/api/health")
            .body(Body::empty())
            .unwrap();

        let res = app(random_path()).oneshot(req).await.unwrap();
        assert_eq!(res.status(), StatusCode::OK);
        let body = to_bytes(res.into_body(), usize::MAX).await.unwrap();
        assert_eq!(body, r#"{"status":"ok"}"#);
    }

    fn random_path() -> PathBuf {
        PathBuf::from("random_path")
    }
}
