use std::{fs, path::Path, sync::Arc, time::Duration};

use axum::{
    body::{Body, to_bytes},
    http::{HeaderMap, Method, Request, StatusCode, header::CONTENT_TYPE},
};
use backend::{AppState, app, config::Config, python::PythonClient};
use serde_json::{Value, json};
use sqlx::{MySqlPool, mysql::MySqlPoolOptions};
use tempfile::TempDir;
use tower::ServiceExt;
use uuid::Uuid;
use wiremock::{
    Mock, MockServer, ResponseTemplate,
    matchers::{body_json, method, path},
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
    assert_eq!(res.body, "h1 { color: red }");
}

#[tokio::test]
async fn unknown_api_path_is_404_not_index() {
    for uri in ["/api", "/api/", "/api/nope"] {
        let res = get(uri).await;
        assert_eq!(res.headers[CONTENT_TYPE], "application/json", "{uri}");

        assert_eq!(res.status, StatusCode::NOT_FOUND);
        assert_eq!(
            res.body,
            r#"{"error":{"code":"not_found","message":"Not found."}}"#
        );
    }
}

#[tokio::test]
async fn api_prefix_never_reads_from_disk() {
    let res = get("/api/secret.txt").await;

    assert_eq!(res.status, StatusCode::NOT_FOUND);
    assert_ne!(res.body, "leak");
}

#[tokio::test]
async fn missing_spa_path_serves_index() {
    let res = get("/search/evidence?q=metformin").await;
    assert_eq!(res.status, StatusCode::OK);
    assert_eq!(res.headers[CONTENT_TYPE], "text/html");
    assert_eq!(res.body, INDEX);
}

async fn search(pool: MySqlPool, python: &MockServer, body: Value, expected: StatusCode) -> Value {
    let request = Request::post("/api/search")
        .header(CONTENT_TYPE, "application/json")
        .body(Body::from(body.to_string()))
        .unwrap();
    let response = app(state(pool, Path::new("."), &python.uri()))
        .oneshot(request)
        .await
        .unwrap();
    assert_eq!(response.status(), expected);
    assert_eq!(response.headers()[CONTENT_TYPE], "application/json");
    serde_json::from_slice(&to_bytes(response.into_body(), 4096).await.unwrap()).unwrap()
}

#[sqlx::test]
async fn search_enriches_ranked_chunks_and_skips_missing_documents(pool: MySqlPool) {
    let article = Uuid::new_v4();
    let pdf = Uuid::new_v4();
    sqlx::query(
        "INSERT INTO documents (id, source, title, status, pmid, journal, year) VALUES
         (?, 'pubmed', 'Trial', 'indexed', '123', 'Journal', 2020),
         (?, 'pdf', 'Guideline', 'indexed', NULL, NULL, NULL)",
    )
    .bind(article)
    .bind(pdf)
    .execute(&pool)
    .await
    .unwrap();

    let python = MockServer::start().await;
    let request = json!({"query":"metformin", "top_k":8});
    let text = "  Dose: 5 mg\n\nNot 50 mg. ";
    Mock::given(method("POST"))
        .and(path("/search"))
        .and(body_json(&request))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({"chunks":[
            {"document_id":article,"chunk_index":2,"text":text,"section":"Abstract","page":null,"score":0.87},
            {"document_id":Uuid::new_v4(),"chunk_index":0,"text":"missing","section":null,"page":null,"score":0.8},
            {"document_id":pdf,"chunk_index":0,"text":"Advice","section":null,"page":1,"score":0.7},
            {"document_id":article,"chunk_index":1,"text":"Results","section":"Abstract","page":null,"score":0.6}
        ]})))
        .expect(1).mount(&python).await;

    let response = search(pool, &python, request, StatusCode::OK).await;
    assert_eq!(
        response,
        json!({"results":[
            {"document_id":article,"title":"Trial","pmid":"123","url":"https://pubmed.ncbi.nlm.nih.gov/123/",
             "journal":"Journal","year":2020,"text":text,"section":"Abstract","score":0.87},
            {"document_id":pdf,"title":"Guideline","pmid":null,"url":null,
             "journal":null,"year":null,"text":"Advice","section":null,"score":0.7},
            {"document_id":article,"title":"Trial","pmid":"123","url":"https://pubmed.ncbi.nlm.nih.gov/123/",
             "journal":"Journal","year":2020,"text":"Results","section":"Abstract","score":0.6}
        ]})
    );
}

#[tokio::test]
async fn search_rejects_invalid_requests_before_calling_python() {
    let python = MockServer::start().await;
    for request in [
        json!({"query":"","top_k":8}),
        json!({"query":" \t","top_k":8}),
        json!({"query":"trial","top_k":0}),
        json!({"query":"trial","top_k":21}),
        json!({"query":"trial"}),
        json!({"query":"trial","top_k":8,"retrieval":"dense","rerank":false}),
    ] {
        let response = search(
            unreachable_pool(),
            &python,
            request,
            StatusCode::UNPROCESSABLE_ENTITY,
        )
        .await;
        assert_eq!(
            response,
            json!({"error":{"code":"bad_request","message":"Invalid request."}})
        );
    }
    assert!(python.received_requests().await.unwrap().is_empty());
}

#[tokio::test]
async fn search_accepts_both_limits_and_skips_mysql_for_empty_results() {
    let python = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/search"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({"chunks":[]})))
        .expect(2)
        .mount(&python)
        .await;
    for top_k in [1, 20] {
        let request = json!({"query":"trial","top_k":top_k});
        let response = search(unreachable_pool(), &python, request, StatusCode::OK).await;
        assert_eq!(response, json!({"results":[]}));
    }
}

#[tokio::test]
async fn search_returns_browser_error_without_python_detail() {
    let python = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/search"))
        .respond_with(ResponseTemplate::new(503).set_body_json(json!({"detail":"private"})))
        .expect(1)
        .mount(&python)
        .await;
    let request = json!({"query":"trial","top_k":8});
    let response = search(
        unreachable_pool(),
        &python,
        request,
        StatusCode::BAD_GATEWAY,
    )
    .await;
    assert_eq!(
        response,
        json!({"error":{"code":"ai_failure","message":"The AI service could not complete the request."}})
    );
}
