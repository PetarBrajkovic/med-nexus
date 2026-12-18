use std::{net::TcpListener, time::Duration};

use axum::{
    Json, Router,
    body::{Body, to_bytes},
    extract::State,
    http::{Request, StatusCode, header::CONTENT_TYPE},
    routing::get,
};
use backend::{error::AppError, python::*};
use serde_json::{Value, json};
use tower::ServiceExt;
use uuid::Uuid;
use wiremock::{
    Mock, MockServer, ResponseTemplate,
    matchers::{body_json, method, path},
};

const DOCUMENT: &str = "6f1c2a9e-3b7d-4c55-9a51-2f0d8e7b1c44";
const SECOND_DOCUMENT: &str = "0b7e0000-0000-4000-8000-000000000000";
const CONTRACT: &str = include_str!("../../docs/api-contract.md");

fn example(section: &str, example_index: usize) -> Value {
    let contract = CONTRACT.replace("\r\n", "\n");
    let heading = format!("### `{section}`\n");
    let (_, rest) = contract.split_once(&heading).expect("missing endpoint");
    let examples = rest.split("\n### ").next().unwrap();
    let block = examples
        .split("```json\n")
        .skip(1)
        .nth(example_index)
        .expect("missing JSON example");
    let (json, _) = block.split_once("```").unwrap();
    let json = json
        .replace("6f1c2a9e-...", DOCUMENT)
        .replace("0b7e...", SECOND_DOCUMENT);
    serde_json::from_str(&json).unwrap()
}

async fn post(server: &MockServer, path_name: &str, request: Value, response: Value) {
    Mock::given(method("POST"))
        .and(path(path_name))
        .and(body_json(request))
        .respond_with(ResponseTemplate::new(200).set_body_json(response))
        .expect(1)
        .mount(server)
        .await;
}

#[tokio::test]
async fn health_matches_contract() {
    let server = MockServer::start().await;
    let ai = PythonClient::new(&server.uri()).unwrap();

    let health = example("GET /health", 0);
    Mock::given(method("GET"))
        .and(path("/health"))
        .respond_with(ResponseTemplate::new(200).set_body_json(health))
        .expect(1)
        .mount(&server)
        .await;
    let health = ai.health().await.unwrap();
    assert_eq!(health.status, "ok");
    assert!(health.qdrant && health.ollama);
}

#[tokio::test]
async fn resolve_matches_contract() {
    let server = MockServer::start().await;
    let ai = PythonClient::new(&server.uri()).unwrap();
    let resolve = "POST /pubmed/resolve";
    let resolved = example(resolve, 2);
    post(
        &server,
        "/pubmed/resolve",
        example(resolve, 0),
        resolved.clone(),
    )
    .await;
    post(&server, "/pubmed/resolve", example(resolve, 1), resolved).await;
    let by_query = ResolveRequest::ByQuery {
        query: "metformin gestational diabetes".into(),
        max_results: Some(100),
    };
    let pmids = vec!["21645374".into(), "18802093".into()];
    let by_pmids = ResolveRequest::ByPmids {
        pmids,
        similar_per_pmid: Some(10),
    };
    for request in [by_query, by_pmids] {
        assert_eq!(
            ai.resolve(&request).await.unwrap().pmids,
            ["21645374", "18802093", "19156208", "..."]
        );
    }
}

#[tokio::test]
async fn fetch_matches_contract() {
    let server = MockServer::start().await;
    let ai = PythonClient::new(&server.uri()).unwrap();
    let pmids = vec!["21645374".into(), "18802093".into()];
    let fetch = "POST /pubmed/fetch";
    post(
        &server,
        "/pubmed/fetch",
        example(fetch, 0),
        example(fetch, 1),
    )
    .await;
    let fetched = ai.fetch(&FetchRequest { pmids }).await.unwrap();
    assert!(fetched.missing.is_empty());
    let article = &fetched.documents[0];
    assert_eq!(article.pmid, "21645374");
    assert_eq!(
        article.title,
        "Do mitochondria play a role in remodelling lace plant leaves during programmed cell death?"
    );
    assert_eq!(article.year, Some(2011));
    assert_eq!(
        article.r#abstract.as_deref(),
        Some("Programmed cell death (PCD) is ...")
    );
    assert_eq!(article.mesh_terms[0], "Mitochondria");
}

#[tokio::test]
async fn index_matches_contract() {
    let server = MockServer::start().await;
    let ai = PythonClient::new(&server.uri()).unwrap();
    let document_id = Uuid::parse_str(DOCUMENT).unwrap();
    let index = "POST /index";
    post(&server, "/index", example(index, 0), example(index, 1)).await;
    let request = IndexRequest {
        documents: vec![IndexDocument {
            document_id,
            pages: vec![IndexPage {
                page: None,
                section: Some("Abstract".into()),
                text: concat!(
                    "Do mitochondria play a role in remodelling lace plant leaves ",
                    "during programmed cell death?\n\nProgrammed cell death (PCD) is ..."
                )
                .into(),
            }],
        }],
    };
    let indexed = ai.index(&request).await.unwrap();
    assert_eq!(indexed.results.len(), 2);
    assert!(matches!(indexed.results[0],
        IndexResult::Indexed { document_id: id, chunk_count: 3 } if id == document_id
    ));
    let second_id = Uuid::parse_str(SECOND_DOCUMENT).unwrap();
    assert!(matches!(&indexed.results[1],
        IndexResult::Failed { document_id, error } if *document_id == second_id && error == "empty text"
    ));
}

#[tokio::test]
async fn search_matches_contract() {
    let server = MockServer::start().await;
    let ai = PythonClient::new(&server.uri()).unwrap();
    let document_id = Uuid::parse_str(DOCUMENT).unwrap();
    let search = "POST /search";
    post(&server, "/search", example(search, 0), example(search, 2)).await;
    let request = SearchRequest {
        query: "Does metformin reduce macrosomia in gestational diabetes?".into(),
        top_k: 8,
    };
    let found = ai.search(&request).await.unwrap();
    assert_eq!(found.chunks[0].document_id, document_id);
    assert_eq!(found.chunks[0].chunk_index, 1);
    assert_eq!(found.chunks[0].section.as_deref(), Some("Abstract"));
}

#[test]
fn resolve_omits_unused_fields_in_both_modes() {
    let query = ResolveRequest::ByQuery {
        query: "diabetes".into(),
        max_results: None,
    };
    let pmids = ResolveRequest::ByPmids {
        pmids: vec!["21645374".into()],
        similar_per_pmid: None,
    };
    assert_eq!(
        serde_json::to_value(query).unwrap(),
        json!({"query":"diabetes"})
    );
    assert_eq!(
        serde_json::to_value(pmids).unwrap(),
        json!({"pmids":["21645374"]})
    );
}

#[test]
fn rejects_invalid_python_base_urls() {
    for base in [
        "x",
        "ftp://localhost",
        "http://localhost?query=x",
        "http://user@localhost",
        "http://localhost/#fragment",
    ] {
        assert!(
            matches!(PythonClient::new(base), Err(ClientConfigError::InvalidBase)),
            "{base}"
        );
    }
}

async fn search_through_handler(
    State(client): State<PythonClient>,
) -> Result<Json<usize>, AppError> {
    let result = client
        .search(&SearchRequest {
            query: "test".into(),
            top_k: 8,
        })
        .await?;
    Ok(Json(result.chunks.len()))
}

async fn assert_error(router: Router, uri: &str, status: StatusCode, code: &str, message: &str) {
    let response = router
        .oneshot(Request::builder().uri(uri).body(Body::empty()).unwrap())
        .await
        .unwrap();
    assert_eq!(response.status(), status);
    assert_eq!(response.headers()[CONTENT_TYPE], "application/json");
    let bytes = to_bytes(response.into_body(), usize::MAX).await.unwrap();
    let body: Value = serde_json::from_slice(&bytes).unwrap();
    assert_eq!(body, json!({"error": {"code":code,"message":message}}));
}

async fn assert_python_error(client: PythonClient, status: StatusCode, code: &str, message: &str) {
    let router = Router::new()
        .route("/", get(search_through_handler))
        .with_state(client);
    assert_error(router, "/", status, code, message).await;
}

#[tokio::test]
async fn handler_translates_a_timeout() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/search"))
        .respond_with(ResponseTemplate::new(200).set_delay(Duration::from_secs(3)))
        .mount(&server)
        .await;
    let client = PythonClient::with_timeout(&server.uri(), Duration::from_millis(400)).unwrap();
    assert_python_error(
        client,
        StatusCode::GATEWAY_TIMEOUT,
        "ai_timeout",
        "The AI service took too long to respond.",
    )
    .await;
    assert_eq!(server.received_requests().await.unwrap().len(), 1);
}

#[tokio::test]
async fn handler_translates_connection_refusal() {
    let socket = TcpListener::bind("127.0.0.1:0").unwrap();
    let address = socket.local_addr().unwrap();
    drop(socket);
    let client =
        PythonClient::with_timeout(&format!("http://{address}"), Duration::from_secs(5)).unwrap();
    assert_python_error(
        client,
        StatusCode::BAD_GATEWAY,
        "ai_unavailable",
        "The AI service is not responding.",
    )
    .await;
}

#[tokio::test]
async fn handler_translates_python_errors_without_leaking_details() {
    for (upstream, public, code, message) in [
        (
            400,
            StatusCode::UNPROCESSABLE_ENTITY,
            "ai_rejected",
            "The AI service rejected the request.",
        ),
        (
            503,
            StatusCode::BAD_GATEWAY,
            "ai_failure",
            "The AI service could not complete the request.",
        ),
        (
            200,
            StatusCode::BAD_GATEWAY,
            "ai_invalid_response",
            "The AI service did not return a valid response.",
        ),
    ] {
        let server = MockServer::start().await;
        Mock::given(method("POST"))
            .and(path("/search"))
            .respond_with(ResponseTemplate::new(upstream).set_body_json(json!({
                "detail": "private infrastructure detail"
            })))
            .expect(1)
            .mount(&server)
            .await;
        assert_python_error(
            PythonClient::new(&server.uri()).unwrap(),
            public,
            code,
            message,
        )
        .await;
    }
}

#[tokio::test]
async fn handler_translates_local_errors() {
    async fn db_failure() -> Result<(), AppError> {
        Err(sqlx::Error::Protocol("private database detail".into()))?;
        Ok(())
    }
    let router = Router::new().route("/db", get(db_failure)).route(
        "/invalid",
        get(|| async { AppError::BadRequest("private validation detail".into()) }),
    );
    assert_error(
        router.clone(),
        "/db",
        StatusCode::INTERNAL_SERVER_ERROR,
        "internal_error",
        "An internal error occurred.",
    )
    .await;
    assert_error(
        router,
        "/invalid",
        StatusCode::UNPROCESSABLE_ENTITY,
        "bad_request",
        "Invalid request.",
    )
    .await;
}
