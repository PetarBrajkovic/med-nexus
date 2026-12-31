mod common;

use std::{fs, net::TcpListener, path::Path, time::Duration};

use axum::{
    body::{Body, to_bytes},
    http::{HeaderMap, Method, Request, StatusCode, header::CONTENT_TYPE},
};
use backend::{AppState, app, audit, identity::Role, python::PythonClient};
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

use common::{signed_in, state};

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

#[sqlx::test]
async fn pdf_upload_rejects_non_multipart_at_api_route(pool: MySqlPool) {
    let state = state(pool.clone(), Path::new("."), "http://127.0.0.1:1");
    let res = signed_in(app(state), &pool, Role::User)
        .await
        .oneshot(
            Request::post("/api/documents/pdf")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(res.status(), StatusCode::UNPROCESSABLE_ENTITY);
    assert_eq!(
        to_bytes(res.into_body(), 4096).await.unwrap(),
        r#"{"error":{"code":"bad_request","message":"Invalid request."}}"#
    );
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
    let pool = state.pool.clone();
    let response = signed_in(app(state), &pool, Role::User)
        .await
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
    let pdf_text = "  Follow-up lasted 12 weeks.\n\nNo participants withdrew. ";
    Mock::given(method("POST"))
        .and(path("/search"))
        .and(body_json(&request))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({"chunks":[
            {"document_id":article,"chunk_index":2,"text":text,"section":"Abstract","page":null,"score":0.87},
            {"document_id":Uuid::new_v4(),"chunk_index":0,"text":"missing","section":null,"page":null,"score":0.8},
            {"document_id":pdf,"chunk_index":0,"text":pdf_text,"section":null,"page":3,"score":0.7},
            {"document_id":article,"chunk_index":1,"text":"Results","section":"Abstract","page":null,"score":0.6}
        ]})))
        .expect(1).mount(&python).await;

    let response = search(pool, &python, request, StatusCode::OK).await;
    assert_eq!(
        response,
        json!({"results":[
            {"document_id":article,"title":"Trial","pmid":"123","url":"https://pubmed.ncbi.nlm.nih.gov/123/",
             "journal":"Journal","year":2020,"text":text,"section":"Abstract","page":null,"score":0.87},
            {"document_id":pdf,"title":"Guideline","pmid":null,"url":null,
             "journal":null,"year":null,"text":pdf_text,"section":null,"page":3,"score":0.7},
            {"document_id":article,"title":"Trial","pmid":"123","url":"https://pubmed.ncbi.nlm.nih.gov/123/",
             "journal":"Journal","year":2020,"text":"Results","section":"Abstract","page":null,"score":0.6}
        ]})
    );
}

#[sqlx::test]
async fn search_rejects_invalid_requests_before_calling_python(pool: MySqlPool) {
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
            pool.clone(),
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

#[sqlx::test]
async fn search_accepts_both_limits_and_saves_empty_results(pool: MySqlPool) {
    let python = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/search"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({"chunks":[]})))
        .expect(2)
        .mount(&python)
        .await;
    for top_k in [1, 20] {
        let request = json!({"query":"trial","top_k":top_k});
        let response = search(pool.clone(), &python, request, StatusCode::OK).await;
        assert_eq!(response, json!({"results":[]}));
    }
    let saved: Vec<Value> = sqlx::query_scalar(
        "SELECT response FROM search_history WHERE kind = 'search' AND question = 'trial'",
    )
    .fetch_all(&pool)
    .await
    .unwrap();
    assert_eq!(saved, [json!({"results":[]}), json!({"results":[]})]);
}

#[sqlx::test]
async fn search_returns_browser_error_without_python_detail(pool: MySqlPool) {
    let python = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/search"))
        .respond_with(ResponseTemplate::new(503).set_body_json(json!({"detail":"private"})))
        .expect(1)
        .mount(&python)
        .await;
    let api = app(state(pool.clone(), Path::new("."), &python.uri()));
    let registered =
        browser_request(&api, Method::POST, "/api/register", None, Some(CREDENTIALS)).await;
    assert_eq!(registered.status(), StatusCode::CREATED);
    let cookie = login(&api, None, "user").await;
    let id = cookie.strip_prefix(SESSION_HEADER).unwrap();
    sqlx::query("UPDATE sessions SET expires_at = UNIX_TIMESTAMP() + 60 WHERE id = ?")
        .bind(id)
        .execute(&pool)
        .await
        .unwrap();

    let response = browser_request(
        &api,
        Method::POST,
        "/api/search",
        Some(&cookie),
        Some(r#"{"query":"trial","top_k":8}"#),
    )
    .await;
    assert_eq!(response.status(), StatusCode::BAD_GATEWAY);
    assert_eq!(session_cookie(&response), cookie);
    assert_eq!(
        response_json(response).await,
        json!({"error":{"code":"ai_failure","message":"The AI service could not complete the request."}})
    );
    let remaining: i64 =
        sqlx::query_scalar("SELECT expires_at - UNIX_TIMESTAMP() FROM sessions WHERE id = ?")
            .bind(id)
            .fetch_one(&pool)
            .await
            .unwrap();
    assert!((28790..=28800).contains(&remaining));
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

async fn reject_upstream_answer(pool: MySqlPool, upstream: Value) -> Value {
    let python = MockServer::start().await;
    mock_answer(&python, ResponseTemplate::new(200).set_body_json(upstream)).await;
    ask(
        state(pool.clone(), Path::new("."), &python.uri()),
        StatusCode::BAD_GATEWAY,
    )
    .await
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

#[sqlx::test]
async fn answer_preserves_abstention_with_or_without_weak_chunks(pool: MySqlPool) {
    let empty = abstained();
    let mut weak = abstained();
    weak["chunks"] = json!([
        {"document_id":TRIAL,"chunk_index":7,"text":"Original weak evidence.","page":2,"section":null,"score":0.08}
    ]);
    for expected in [empty, weak] {
        let python = MockServer::start().await;
        mock_answer(&python, ResponseTemplate::new(200).set_body_json(&expected)).await;
        let result = ask(
            state(pool.clone(), Path::new("."), &python.uri()),
            StatusCode::OK,
        )
        .await;
        assert_eq!(result, expected);
    }
}

#[sqlx::test]
async fn answer_rejects_abstention_without_an_explicit_answer(pool: MySqlPool) {
    let mut upstream = abstained();
    upstream.as_object_mut().unwrap().remove("answer");
    let result = reject_upstream_answer(pool.clone(), upstream).await;
    assert_eq!(result, invalid_answer());
}

#[sqlx::test]
async fn answer_rejects_positional_upstream_responses(pool: MySqlPool) {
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
        let result = reject_upstream_answer(pool.clone(), upstream).await;
        assert_eq!(result, invalid_answer());
    }
}

#[sqlx::test]
async fn answer_rejects_positional_records_inside_upstream_objects(pool: MySqlPool) {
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
        let result = reject_upstream_answer(pool.clone(), upstream).await;
        assert_eq!(result, invalid_answer(), "{record}");
    }
}

#[sqlx::test]
async fn answer_rejects_invalid_references_and_inconsistent_states_before_mysql(pool: MySqlPool) {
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
        let result = reject_upstream_answer(pool.clone(), upstream).await;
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

#[sqlx::test]
async fn answer_only_accepts_an_object_with_one_nonblank_question(pool: MySqlPool) {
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
            state(pool.clone(), Path::new("."), &python.uri()),
            "/api/answer",
            body,
            StatusCode::UNPROCESSABLE_ENTITY,
        )
        .await;
        assert_eq!(result, error_body("bad_request", "Invalid request."));
    }
    assert!(python.received_requests().await.unwrap().is_empty());
}

#[sqlx::test]
async fn answer_translates_upstream_failures_without_detail_or_abstention(pool: MySqlPool) {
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
            ask(
                state(pool.clone(), Path::new("."), &python.uri()),
                public_status
            )
            .await,
            expected
        );
    }

    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let addr = listener.local_addr().unwrap();
    drop(listener);
    assert_eq!(
        ask(
            state(pool.clone(), Path::new("."), &format!("http://{addr}")),
            StatusCode::BAD_GATEWAY
        )
        .await,
        error_body("ai_unavailable", "The AI service is not responding.")
    );
}

#[sqlx::test]
async fn answer_translates_upstream_timeout(pool: MySqlPool) {
    let python = MockServer::start().await;
    mock_answer(
        &python,
        ResponseTemplate::new(200)
            .set_body_json(abstained())
            .set_delay(Duration::from_secs(3)),
    )
    .await;
    let mut state = state(pool.clone(), Path::new("."), &python.uri());
    state.python = PythonClient::with_timeout(&python.uri(), Duration::from_millis(400)).unwrap();
    assert_eq!(
        ask(state, StatusCode::GATEWAY_TIMEOUT).await,
        error_body("ai_timeout", "The AI service took too long to respond.")
    );
}

const CREDENTIALS: &str = r#"{"email":"reader@example.org","password":"example phrase"}"#;
const SESSION_HEADER: &str = "mednexus_session=";

async fn browser_request(
    api: &axum::Router,
    method: Method,
    uri: &str,
    cookie: Option<&str>,
    json: Option<&str>,
) -> axum::response::Response {
    let mut request = Request::builder()
        .method(method)
        .uri(uri)
        .header("origin", common::ORIGIN);
    if let Some(cookie) = cookie {
        request = request.header("cookie", cookie);
    }
    if json.is_some() {
        request = request.header(CONTENT_TYPE, "application/json");
    }
    api.clone()
        .oneshot(
            request
                .body(Body::from(json.unwrap_or_default().to_owned()))
                .unwrap(),
        )
        .await
        .unwrap()
}

async fn response_json(response: axum::response::Response) -> Value {
    assert_eq!(response.headers()[CONTENT_TYPE], "application/json");
    serde_json::from_slice(&to_bytes(response.into_body(), 4096).await.unwrap()).unwrap()
}

async fn login(api: &axum::Router, old_cookie: Option<&str>, role: &str) -> String {
    let res = browser_request(
        api,
        Method::POST,
        "/api/login",
        old_cookie,
        Some(CREDENTIALS),
    )
    .await;
    assert_eq!(res.status(), StatusCode::OK);
    let cookie = session_cookie(&res).to_owned();
    assert_eq!(
        response_json(res).await,
        json!({"email":"reader@example.org","role":role})
    );
    cookie
}

fn session_cookie(response: &axum::response::Response) -> &str {
    let header = response.headers()["set-cookie"].to_str().unwrap();
    let cookie = header.split(';').next().unwrap();
    assert!(cookie.starts_with(SESSION_HEADER));
    for attribute in ["HttpOnly", "SameSite=Lax", "Path=/api", "Max-Age=28800"] {
        assert!(
            header.split("; ").any(|item| item == attribute),
            "missing {attribute}: {header}"
        );
    }
    cookie
}

#[sqlx::test]
async fn registration_login_rotation_rolling_expiry_and_logout(pool: MySqlPool) {
    let state = state(pool.clone(), Path::new("."), "http://127.0.0.1:1");
    let api = app(state.clone());
    for (body, expected) in [
        (
            r#"{"email":"reader@example.org","password":"short"}"#,
            StatusCode::UNPROCESSABLE_ENTITY,
        ),
        (CREDENTIALS, StatusCode::CREATED),
        (CREDENTIALS, StatusCode::CONFLICT),
    ] {
        let response = browser_request(&api, Method::POST, "/api/register", None, Some(body)).await;
        assert_eq!(response.status(), expected);
        assert!(!response.headers().contains_key("set-cookie"));
    }
    let response = browser_request(
        &api,
        Method::POST,
        "/api/login",
        None,
        Some(r#"{"email":"reader@example.org","password":"not the password"}"#),
    )
    .await;
    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
    assert_eq!(
        response_json(response).await,
        error_body("invalid_credentials", "Wrong email or password")
    );

    let first = login(&api, None, "user").await;
    let current = login(&api, Some(&first), "user").await;
    assert_ne!(first, current);
    let old = browser_request(&api, Method::GET, "/api/me", Some(&first), None).await;
    assert_eq!(old.status(), StatusCode::UNAUTHORIZED);

    let id = current.strip_prefix(SESSION_HEADER).unwrap();
    let row: (Value, i64) =
        sqlx::query_as("SELECT data, expires_at - UNIX_TIMESTAMP() FROM sessions WHERE id = ?")
            .bind(id)
            .fetch_one(&pool)
            .await
            .unwrap();
    let user_id: u64 = sqlx::query_scalar("SELECT id FROM users")
        .fetch_one(&pool)
        .await
        .unwrap();
    assert_eq!(row.0, json!({"user_id":user_id}));
    assert!((28790..=28800).contains(&row.1));
    sqlx::query("UPDATE sessions SET expires_at = UNIX_TIMESTAMP() + 60 WHERE id = ?")
        .bind(id)
        .execute(&pool)
        .await
        .unwrap();
    let api = app(state);
    let me = browser_request(&api, Method::GET, "/api/me", Some(&current), None).await;
    assert_eq!(me.status(), StatusCode::OK);
    assert!(
        me.headers()["set-cookie"]
            .to_str()
            .unwrap()
            .contains("Max-Age=28800")
    );
    assert_eq!(
        response_json(me).await,
        json!({"email":"reader@example.org","role":"user"})
    );
    let remaining: i64 =
        sqlx::query_scalar("SELECT expires_at - UNIX_TIMESTAMP() FROM sessions WHERE id = ?")
            .bind(id)
            .fetch_one(&pool)
            .await
            .unwrap();
    assert!((28790..=28800).contains(&remaining));

    let logout = browser_request(&api, Method::POST, "/api/logout", Some(&current), None).await;
    assert_eq!(logout.status(), StatusCode::NO_CONTENT);
    assert!(
        logout.headers()["set-cookie"]
            .to_str()
            .unwrap()
            .contains("Max-Age=0")
    );
    let sessions: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM sessions")
        .fetch_one(&pool)
        .await
        .unwrap();
    assert_eq!(sessions, 0);
    assert_eq!(
        browser_request(&api, Method::GET, "/api/me", Some(&current), None)
            .await
            .status(),
        StatusCode::UNAUTHORIZED
    );
    let audit = audit::list(&pool, 1, 20).await.unwrap();
    let recorded: Vec<_> = audit
        .items
        .into_iter()
        .map(|event| (event.action, event.actor_user_id, event.details))
        .collect();
    assert_eq!(
        recorded,
        [
            ("logged_out".into(), Some(user_id), json!({})),
            ("logged_in".into(), Some(user_id), json!({})),
            ("logged_in".into(), Some(user_id), json!({})),
            (
                "login_failed".into(),
                None,
                json!({"email":"reader@example.org"})
            ),
            ("registered".into(), Some(user_id), json!({})),
        ]
    );
}

#[sqlx::test]
async fn missing_audit_storage_blocks_sign_in_but_not_rejection_or_logout(pool: MySqlPool) {
    let api = app(state(pool.clone(), Path::new("."), "http://127.0.0.1:1"));
    let reg = browser_request(&api, Method::POST, "/api/register", None, Some(CREDENTIALS)).await;
    assert_eq!(reg.status(), StatusCode::CREATED);
    let cookie = login(&api, None, "user").await;
    sqlx::query("RENAME TABLE audit_log TO unavailable_audit_log")
        .execute(&pool)
        .await
        .unwrap();
    let rejected = browser_request(
        &api,
        Method::POST,
        "/api/login",
        None,
        Some(r#"{"email":"unknown@example.org","password":"not the password"}"#),
    )
    .await;
    assert_eq!(rejected.status(), StatusCode::UNAUTHORIZED);
    assert_eq!(
        response_json(rejected).await,
        error_body("invalid_credentials", "Wrong email or password")
    );
    let blocked = browser_request(&api, Method::POST, "/api/login", None, Some(CREDENTIALS)).await;
    assert_eq!(blocked.status(), StatusCode::INTERNAL_SERVER_ERROR);
    assert!(!blocked.headers().contains_key("set-cookie"));
    let registration = browser_request(
        &api,
        Method::POST,
        "/api/register",
        None,
        Some(r#"{"email":"other@example.org","password":"not the password"}"#),
    )
    .await;
    assert_eq!(registration.status(), StatusCode::INTERNAL_SERVER_ERROR);
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT COUNT(*) FROM users")
            .fetch_one(&pool)
            .await
            .unwrap(),
        1
    );
    let logout = browser_request(&api, Method::POST, "/api/logout", Some(&cookie), None).await;
    assert_eq!(logout.status(), StatusCode::NO_CONTENT);
    let revoked = browser_request(&api, Method::GET, "/api/me", Some(&cookie), None).await;
    assert_eq!(revoked.status(), StatusCode::UNAUTHORIZED);
}

#[tokio::test]
async fn private_routes_reject_requests_without_a_session() {
    let api = app(state(
        unreachable_pool(),
        Path::new("."),
        "http://127.0.0.1:1",
    ));
    for (method, path) in [
        (Method::GET, "/api/me"),
        (Method::POST, "/api/logout"),
        (Method::POST, "/api/search"),
        (Method::POST, "/api/answer"),
        (Method::POST, "/api/documents/pdf"),
        (
            Method::GET,
            "/api/documents/0b7e0000-0000-4000-8000-000000000000/summary",
        ),
        (Method::POST, "/api/imports/pubmed"),
        (Method::GET, "/api/imports/42"),
        (Method::POST, "/api/imports/42/retry"),
    ] {
        let response = browser_request(&api, method, path, None, None).await;
        assert_eq!(response.status(), StatusCode::UNAUTHORIZED, "{path}");
        assert_eq!(
            response_json(response).await,
            error_body("unauthorized", "Sign in required.")
        );
    }
}

#[sqlx::test]
async fn demotion_and_expiry_take_effect_with_the_same_cookie(pool: MySqlPool) {
    use backend::identity::{Credentials, seed_admin};
    seed_admin(
        &pool,
        Some(serde_json::from_str::<Credentials>(CREDENTIALS).unwrap()),
    )
    .await
    .unwrap();
    sqlx::query("INSERT INTO ingest_jobs (id, kind, params) VALUES (42, 'pubmed', JSON_OBJECT())")
        .execute(&pool)
        .await
        .unwrap();
    let api = app(state(pool.clone(), Path::new("."), "http://127.0.0.1:1"));
    let cookie = login(&api, None, "admin").await;
    assert_eq!(
        browser_request(&api, Method::GET, "/api/imports/42", Some(&cookie), None)
            .await
            .status(),
        StatusCode::OK
    );
    sqlx::query("UPDATE users SET role = 'user'")
        .execute(&pool)
        .await
        .unwrap();
    let me = browser_request(&api, Method::GET, "/api/me", Some(&cookie), None).await;
    assert_eq!(response_json(me).await["role"], "user");
    for (method, path) in [
        (Method::POST, "/api/imports/pubmed"),
        (Method::GET, "/api/imports/42"),
        (Method::POST, "/api/imports/42/retry"),
    ] {
        let response = browser_request(&api, method, path, Some(&cookie), None).await;
        assert_eq!(response.status(), StatusCode::FORBIDDEN, "{path}");
        assert_eq!(
            response_json(response).await,
            error_body("forbidden", "Admin role required.")
        );
    }

    sqlx::query("UPDATE sessions SET expires_at = UNIX_TIMESTAMP() - 1")
        .execute(&pool)
        .await
        .unwrap();
    let expired = browser_request(&api, Method::GET, "/api/me", Some(&cookie), None).await;
    assert_eq!(expired.status(), StatusCode::UNAUTHORIZED);
    assert!(
        expired.headers()["set-cookie"]
            .to_str()
            .unwrap()
            .contains("Max-Age=0")
    );
}

#[sqlx::test]
async fn csrf_rejects_cross_origin_and_missing_origin_even_with_a_valid_session(pool: MySqlPool) {
    let api = app(state(pool.clone(), Path::new("."), "http://127.0.0.1:1"));
    let response =
        browser_request(&api, Method::POST, "/api/register", None, Some(CREDENTIALS)).await;
    assert_eq!(response.status(), StatusCode::CREATED);
    let cookie = login(&api, None, "user").await;
    for (path, origin, mime) in [
        ("/api/register", None, "application/json"),
        ("/api/login", Some("http://other.test"), "application/json"),
        (
            "/api/documents/pdf",
            Some("http://other.test"),
            "multipart/form-data; boundary=pdf",
        ),
        ("/api/logout", None, "text/plain"),
    ] {
        let mut request = Request::post(path)
            .header("cookie", &cookie)
            .header(CONTENT_TYPE, mime)
            .header("host", "other.test");
        if let Some(origin) = origin {
            request = request.header("origin", origin);
        }
        let response = api
            .clone()
            .oneshot(request.body(Body::empty()).unwrap())
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::FORBIDDEN, "{path}");
        assert_eq!(
            response_json(response).await,
            error_body("untrusted_origin", "Untrusted request Origin.")
        );
    }
    let me = browser_request(&api, Method::GET, "/api/me", Some(&cookie), None).await;
    assert_eq!(me.status(), StatusCode::OK);
}
