use std::{fs, path::Path, sync::Arc, time::Duration};

use axum::{
    body::{Body, to_bytes},
    http::{HeaderMap, Method, Request, StatusCode, header::CONTENT_TYPE},
};
use backend::{AppState, app, config::Config, python::PythonClient};
use sqlx::{MySqlPool, mysql::MySqlPoolOptions};
use tempfile::TempDir;
use tower::ServiceExt;
use wiremock::{
    Mock, MockServer, ResponseTemplate,
    matchers::{method, path},
};

const INDEX: &str = "<h1>hi</h1>";

fn static_site() -> TempDir {
    let dir = TempDir::new().unwrap();
    fs::write(dir.path().join("index.html"), INDEX).unwrap();
    fs::write(dir.path().join("style.css"), "h1 { color: red }").unwrap();
    fs::create_dir(dir.path().join("api")).unwrap();
    fs::write(dir.path().join("api").join("secret.txt"), "leak").unwrap();
    dir
}

struct Reply {
    status: StatusCode,
    headers: HeaderMap,
    body: String,
}

fn state(pool: MySqlPool, static_dir: &Path, python_url: &str) -> AppState {
    AppState {
        pool,
        python: PythonClient::new(python_url).unwrap(),
        config: Arc::new(Config {
            database_url: String::new(),
            python_url: python_url.into(),
            bind_address: "127.0.0.1:0".parse().unwrap(),
            static_dir: static_dir.into(),
        }),
    }
}

fn unreachable_pool() -> MySqlPool {
    MySqlPoolOptions::new()
        .acquire_timeout(Duration::from_millis(500))
        .connect_lazy("mysql://nobody@127.0.0.1:1/none")
        .unwrap()
}

async fn send_with(pool: MySqlPool, method: Method, uri: &str, python_url: &str) -> Reply {
    let site = static_site();
    let req = Request::builder()
        .method(method)
        .uri(uri)
        .body(Body::empty())
        .unwrap();
    let res = app(state(pool, site.path(), python_url))
        .oneshot(req)
        .await
        .unwrap();

    let status = res.status();
    let headers = res.headers().clone();
    let bytes = to_bytes(res.into_body(), usize::MAX).await.unwrap();
    let body = String::from_utf8(bytes.to_vec()).unwrap();
    Reply {
        status,
        headers,
        body,
    }
}

async fn send(method: Method, uri: &str) -> Reply {
    send_with(unreachable_pool(), method, uri, "http://127.0.0.1:1").await
}

async fn get(uri: &str) -> Reply {
    send(Method::GET, uri).await
}

async fn healthy_python() -> MockServer {
    let python = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/health"))
        .respond_with(ResponseTemplate::new(200).set_body_json(serde_json::json!({
            "status": "ok", "qdrant": true, "ollama": true
        })))
        .expect(1)
        .mount(&python)
        .await;
    python
}

#[tokio::test]
async fn health_reports_ai_up_even_when_db_is_down() {
    let python = healthy_python().await;
    let res = send_with(
        unreachable_pool(),
        Method::GET,
        "/api/health",
        &python.uri(),
    )
    .await;
    assert_eq!(res.status, StatusCode::OK);
    assert_eq!(res.body, r#"{"status":"ok","db":false,"ai":true}"#);
}

#[sqlx::test]
async fn health_reports_db_up(pool: MySqlPool) {
    let python = healthy_python().await;
    let res = send_with(pool, Method::GET, "/api/health", &python.uri()).await;

    assert_eq!(res.status, StatusCode::OK);
    assert_eq!(res.headers[CONTENT_TYPE], "application/json");
    assert_eq!(res.body, r#"{"status":"ok","db":true,"ai":true}"#);
}

#[tokio::test]
async fn health_stays_200_when_db_is_down() {
    let res = get("/api/health").await;

    assert_eq!(res.status, StatusCode::OK);
    assert_eq!(res.body, r#"{"status":"ok","db":false,"ai":false}"#);
}

#[tokio::test]
async fn health_rejects_other_methods() {
    let res = send(Method::POST, "/api/health").await;
    assert_eq!(res.status, StatusCode::METHOD_NOT_ALLOWED);
    assert_eq!(res.headers[axum::http::header::ALLOW], "GET,HEAD");
    assert_eq!(
        res.body,
        r#"{"error":{"code":"method_not_allowed","message":"Method not allowed."}}"#
    );
}

#[tokio::test]
async fn root_serves_index_html() {
    let res = get("/").await;

    assert_eq!(res.status, StatusCode::OK);
    assert_eq!(res.headers[CONTENT_TYPE], "text/html");
    assert_eq!(res.body, INDEX);
}

#[tokio::test]
async fn static_files_get_their_content_type() {
    let res = get("/style.css").await;

    assert_eq!(res.status, StatusCode::OK);
    assert_eq!(res.headers[CONTENT_TYPE], "text/css");
}

#[tokio::test]
async fn unknown_api_path_is_404_not_index() {
    let res = get("/api/nope").await;

    assert_eq!(res.status, StatusCode::NOT_FOUND);
    assert_eq!(
        res.body,
        r#"{"error":{"code":"not_found","message":"Not found."}}"#
    );
}

#[tokio::test]
async fn api_prefix_never_reads_from_disk() {
    let res = get("/api/secret.txt").await;

    assert_eq!(res.status, StatusCode::NOT_FOUND);
    assert_ne!(res.body, "leak");
}

#[tokio::test]
async fn unknown_static_path_is_404() {
    let res = get("/nesto_tamo/ne_postoji").await;
    assert_eq!(res.status, StatusCode::NOT_FOUND);
}
