use std::{fs, net::TcpListener, path::Path, sync::Arc, time::Duration};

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
    post_json(
        state(pool, Path::new("."), &python.uri()),
        "/api/search",
        body,
        expected,
    )
    .await
}

async fn post_json(state: AppState, uri: &str, body: Value, expected: StatusCode) -> Value {
    post_json_text(state, uri, body.to_string(), expected).await
}

async fn post_json_text(
    state: AppState,
    uri: &str,
    body: impl Into<Body>,
    expected: StatusCode,
) -> Value {
    let request = Request::post(uri)
        .header(CONTENT_TYPE, "application/json")
        .body(body.into())
        .unwrap();
    let response = app(state).oneshot(request).await.unwrap();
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

const QUESTION: &str = "What did the trial measure?";
const TRIAL: &str = "6f1c2a9e-4702-4a8f-a650-a61b84d36d5b";
const PDF: &str = "0b7e0000-0000-4000-8000-000000000000";

fn answered() -> Value {
    json!({
        "abstained": false,
        "answer": "The trial measured sleep [1]. Sleep was recorded daily [1][2].",
        "key_findings": [{"text":"Daily sleep records", "citations":[1, 2]}],
        "citations": [
            {"marker":2, "document_id":PDF, "chunk_index":3},
            {"marker":1, "document_id":TRIAL, "chunk_index":3}
        ],
        "chunks": [
            {"document_id":TRIAL,"chunk_index":0,"text":"Trial introduction.","page":null,"section":"Intro","score":0.90},
            {"document_id":TRIAL,"chunk_index":3,"text":"  Sleep was recorded daily.\n", "page":null,"section":"Abstract","score":0.87},
            {"document_id":PDF,"chunk_index":3,"text":"Schedule for recording sleep.","page":7,"section":null,"score":0.80}
        ]
    })
}

fn abstained() -> Value {
    json!({
        "abstained": true, "reason":"insufficient_evidence", "answer":null,
        "key_findings":[], "citations":[], "chunks":[]
    })
}

async fn mock_answer(python: &MockServer, response: ResponseTemplate) {
    Mock::given(method("POST"))
        .and(path("/answer"))
        .and(body_json(
            json!({"question": QUESTION, "top_k": 8, "use_retrieval": true}),
        ))
        .respond_with(response)
        .expect(1)
        .mount(python)
        .await;
}

async fn ask(state: AppState, expected: StatusCode) -> Value {
    post_json(state, "/api/answer", json!({"question":QUESTION}), expected).await
}

async fn answer_without_db(python_url: &str) -> AppState {
    let pool = unreachable_pool();
    pool.close().await;
    state(pool, Path::new("."), python_url)
}

fn error_body(code: &str, message: &str) -> Value {
    json!({"error":{"code":code,"message":message}})
}

fn invalid_answer() -> Value {
    error_body(
        "ai_invalid_response",
        "The AI service did not return a valid response.",
    )
}

#[sqlx::test]
async fn answer_enriches_citations_by_document_and_preserves_original_chunks(pool: MySqlPool) {
    sqlx::query(
        "INSERT INTO documents (id, source, title, status, pmid) VALUES
         (?, 'pubmed', 'Example trial', 'indexed', '123'),
         (?, 'pdf', 'Sleep guide', 'indexed', NULL)",
    )
    .bind(Uuid::parse_str(TRIAL).unwrap())
    .bind(Uuid::parse_str(PDF).unwrap())
    .execute(&pool)
    .await
    .unwrap();

    let python = MockServer::start().await;
    let mut expected = answered();
    mock_answer(&python, ResponseTemplate::new(200).set_body_json(&expected)).await;
    expected["citations"] = json!([
        {"marker":2, "document_id":PDF, "chunk_index":3,
         "title":"Sleep guide", "pmid":null, "url":null},
        {"marker":1, "document_id":TRIAL, "chunk_index":3,
         "title":"Example trial", "pmid":"123", "url":"https://pubmed.ncbi.nlm.nih.gov/123/"}
    ]);
    let result = ask(state(pool, Path::new("."), &python.uri()), StatusCode::OK).await;
    assert_eq!(result, expected);
}

#[tokio::test]
async fn answer_preserves_abstention_with_or_without_weak_chunks_without_mysql() {
    let empty = abstained();
    let mut weak = abstained();
    weak["chunks"] = json!([
        {"document_id":TRIAL,"chunk_index":7,"text":"Original weak evidence.","page":2,"section":null,"score":0.08}
    ]);
    for expected in [empty, weak] {
        let python = MockServer::start().await;
        mock_answer(&python, ResponseTemplate::new(200).set_body_json(&expected)).await;
        let result = ask(answer_without_db(&python.uri()).await, StatusCode::OK).await;
        assert_eq!(result, expected);
    }
}

#[tokio::test]
async fn answer_rejects_abstention_without_an_explicit_answer() {
    let python = MockServer::start().await;
    let mut upstream = abstained();
    upstream.as_object_mut().unwrap().remove("answer");
    mock_answer(&python, ResponseTemplate::new(200).set_body_json(upstream)).await;
    let result = ask(
        answer_without_db(&python.uri()).await,
        StatusCode::BAD_GATEWAY,
    )
    .await;
    assert_eq!(result, invalid_answer());
}

#[tokio::test]
async fn answer_rejects_positional_upstream_responses() {
    let response = answered();
    for upstream in [
        json!([true, "insufficient_evidence", null, [], [], []]),
        json!([
            false,
            null,
            response["answer"],
            response["key_findings"],
            response["citations"],
            response["chunks"]
        ]),
    ] {
        let python = MockServer::start().await;
        mock_answer(&python, ResponseTemplate::new(200).set_body_json(upstream)).await;
        let result = ask(
            answer_without_db(&python.uri()).await,
            StatusCode::BAD_GATEWAY,
        )
        .await;
        assert_eq!(result, invalid_answer());
    }
}

#[tokio::test]
async fn answer_rejects_positional_records_inside_upstream_objects() {
    let mut weak = abstained();
    weak["chunks"] = json!([[TRIAL, 7, "Original weak evidence.", 2, null, 0.08]]);
    let mut finding = answered();
    finding["key_findings"][0] = json!(["Daily sleep records", [1, 2]]);
    let mut citation = answered();
    citation["citations"][0] = json!([2, PDF, 3]);
    for (record, upstream) in [
        ("chunk", weak),
        ("finding", finding),
        ("citation", citation),
    ] {
        let python = MockServer::start().await;
        mock_answer(&python, ResponseTemplate::new(200).set_body_json(upstream)).await;
        let result = ask(
            answer_without_db(&python.uri()).await,
            StatusCode::BAD_GATEWAY,
        )
        .await;
        assert_eq!(result, invalid_answer(), "{record}");
    }
}

#[tokio::test]
async fn answer_rejects_invalid_references_and_inconsistent_states_before_mysql() {
    for (pointer, value) in [
        ("/abstained", json!(true)),
        ("/reason", json!("insufficient_evidence")),
        ("/citations/0/chunk_index", json!(0)),
        ("/citations/0/marker", json!(1)),
        ("/citations/0/marker", json!(0)),
        ("/chunks/0/chunk_index", json!(3)),
        ("/answer", json!("The study measured sleep [99].")),
        ("/answer", json!("The study measured sleep.")),
        ("/key_findings/0/citations/0", json!(99)),
        ("/key_findings/0/citations", json!([])),
        ("/key_findings/0/text", json!("")),
        ("/key_findings/0/text", json!(" \t\n")),
    ] {
        let mut upstream = answered();
        upstream["reason"] = Value::Null;
        *upstream.pointer_mut(pointer).unwrap() = value;
        let python = MockServer::start().await;
        mock_answer(&python, ResponseTemplate::new(200).set_body_json(upstream)).await;
        let result = ask(
            answer_without_db(&python.uri()).await,
            StatusCode::BAD_GATEWAY,
        )
        .await;
        assert_eq!(result, invalid_answer(), "{pointer}");
    }
}

#[sqlx::test]
async fn answer_does_not_return_partial_evidence_when_a_cited_document_is_missing(pool: MySqlPool) {
    sqlx::query(
        "INSERT INTO documents (id, source, title, status) VALUES (?, 'pdf', 'Sleep guide', 'indexed')",
    )
    .bind(Uuid::parse_str(PDF).unwrap())
    .execute(&pool)
    .await
    .unwrap();
    let python = MockServer::start().await;
    mock_answer(
        &python,
        ResponseTemplate::new(200).set_body_json(answered()),
    )
    .await;
    let result = ask(
        state(pool, Path::new("."), &python.uri()),
        StatusCode::BAD_GATEWAY,
    )
    .await;
    assert_eq!(result, invalid_answer());
}

#[tokio::test]
async fn answer_only_accepts_an_object_with_one_nonblank_question() {
    let python = MockServer::start().await;
    for body in [
        r#"{}"#,
        r#"{"question":" \t"}"#,
        r#"{"question":42}"#,
        r#"{"question":"Trial?","top_k":8}"#,
        r#"{"question":"Trial?","use_retrieval":false}"#,
        r#"{"question":"Trial?","decision":true}"#,
        r#"{"question":"Trial?","question":"Sleep?"}"#,
        r#"["What did the trial measure?"]"#,
    ] {
        let result = post_json_text(
            answer_without_db(&python.uri()).await,
            "/api/answer",
            body,
            StatusCode::UNPROCESSABLE_ENTITY,
        )
        .await;
        assert_eq!(result, error_body("bad_request", "Invalid request."));
    }
    assert!(python.received_requests().await.unwrap().is_empty());
}

#[tokio::test]
async fn answer_translates_upstream_failures_without_detail_or_abstention() {
    for (status, public_status, expected) in [
        (
            422,
            StatusCode::UNPROCESSABLE_ENTITY,
            error_body("ai_rejected", "The AI service rejected the request."),
        ),
        (
            503,
            StatusCode::BAD_GATEWAY,
            error_body(
                "ai_failure",
                "The AI service could not complete the request.",
            ),
        ),
        (200, StatusCode::BAD_GATEWAY, invalid_answer()),
    ] {
        let python = MockServer::start().await;
        mock_answer(
            &python,
            ResponseTemplate::new(status).set_body_json(json!({"detail":"private"})),
        )
        .await;
        assert_eq!(
            ask(answer_without_db(&python.uri()).await, public_status).await,
            expected
        );
    }

    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    drop(listener);
    assert_eq!(
        ask(
            answer_without_db(&format!("http://{addr}")).await,
            StatusCode::BAD_GATEWAY
        )
        .await,
        error_body("ai_unavailable", "The AI service is not responding.")
    );
}

#[tokio::test]
async fn answer_translates_upstream_timeout() {
    let python = MockServer::start().await;
    mock_answer(
        &python,
        ResponseTemplate::new(200)
            .set_body_json(abstained())
            .set_delay(Duration::from_secs(3)),
    )
    .await;
    let mut state = answer_without_db(&python.uri()).await;
    state.python = PythonClient::with_timeout(&python.uri(), Duration::from_millis(400)).unwrap();
    assert_eq!(
        ask(state, StatusCode::GATEWAY_TIMEOUT).await,
        error_body("ai_timeout", "The AI service took too long to respond.")
    );
}
