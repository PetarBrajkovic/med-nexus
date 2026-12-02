use std::fs;

use axum::{
    body::{Body, to_bytes},
    http::{HeaderMap, Method, Request, StatusCode, header::CONTENT_TYPE},
};
use backend::app;
use tempfile::TempDir;
use tower::ServiceExt;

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

async fn send(method: Method, uri: &str) -> Reply {
    let site = static_site();
    let req = Request::builder()
        .method(method)
        .uri(uri)
        .body(Body::empty())
        .unwrap();
    let res = app(site.path().into()).oneshot(req).await.unwrap();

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

async fn get(uri: &str) -> Reply {
    send(Method::GET, uri).await
}

#[tokio::test]
async fn health_returns_ok_json() {
    let res = get("/api/health").await;

    assert_eq!(res.status, StatusCode::OK);
    assert_eq!(res.headers[CONTENT_TYPE], "application/json");
    assert_eq!(res.body, r#"{"status":"ok"}"#);
}

#[tokio::test]
async fn health_rejects_other_methods() {
    let res = send(Method::POST, "/api/health").await;
    assert_eq!(res.status, StatusCode::METHOD_NOT_ALLOWED);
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
    assert_ne!(res.body, INDEX);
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
