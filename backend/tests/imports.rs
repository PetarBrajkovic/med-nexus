use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use backend::{
    AppState, app,
    config::Config,
    db::documents::{DocumentStatus, find_by_pmid},
    python::PythonClient,
};
use serde_json::{Value, json};
use sqlx::MySqlPool;
use std::{sync::Arc, time::Duration};
use tower::ServiceExt;
use wiremock::{
    Mock, MockServer, ResponseTemplate,
    matchers::{body_json, method, path},
};

async fn import(
    pool: &MySqlPool,
    server: &MockServer,
    request: Value,
    status: StatusCode,
) -> Value {
    let state = AppState {
        pool: pool.clone(),
        python: PythonClient::new(&server.uri()).unwrap(),
        config: Arc::new(Config {
            database_url: String::new(),
            python_url: server.uri(),
            bind_address: "127.0.0.1:0".parse().unwrap(),
            static_dir: ".".into(),
        }),
    };
    let req = Request::post("/api/imports/pubmed")
        .header("content-type", "application/json")
        .body(Body::from(request.to_string()))
        .unwrap();
    let response = app(state).oneshot(req).await.unwrap();
    assert_eq!(response.status(), status);
    serde_json::from_slice(&to_bytes(response.into_body(), 4096).await.unwrap()).unwrap()
}

fn article(pmid: &str) -> Value {
    json!({"pmid":pmid,"title":format!("Title {pmid}"),"abstract":"Evidence", "authors":["Smith"],"mesh_terms":[]})
}

async fn post(server: &MockServer, endpoint: &str, body: Value, reply: ResponseTemplate) {
    Mock::given(method("POST"))
        .and(path(endpoint))
        .and(body_json(body))
        .respond_with(reply)
        .expect(1)
        .mount(server)
        .await;
}

fn ok(value: Value) -> ResponseTemplate {
    ResponseTemplate::new(200).set_body_json(value)
}

async fn mock_articles(server: &MockServer, ids: &[&str]) -> Value {
    let request = json!({"pmids":ids});
    post(
        server,
        "/pubmed/resolve",
        request.clone(),
        ok(request.clone()),
    )
    .await;
    let articles: Vec<_> = ids.iter().map(|id| article(id)).collect();
    post(
        server,
        "/pubmed/fetch",
        request.clone(),
        ok(json!({"documents":articles,"missing":[]})),
    )
    .await;
    request
}

fn indexed(doc: &Value) -> Value {
    json!({"document_id":doc["document_id"],"status":"indexed","chunk_count":1})
}

#[sqlx::test]
async fn saves_pending_before_indexing_title_and_abstract(pool: MySqlPool) {
    let server = MockServer::start().await;
    let request = mock_articles(&server, &["42"]).await;
    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
    Mock::given(method("POST"))
        .and(path("/index"))
        .respond_with(move |r: &wiremock::Request| {
            let docs = r.body_json::<Value>().unwrap();
            tx.send(docs.clone()).unwrap();
            ok(json!({"results":[indexed(&docs["documents"][0])]}))
                .set_delay(Duration::from_millis(100))
        })
        .expect(1)
        .mount(&server)
        .await;
    let run = import(&pool, &server, request, StatusCode::OK);
    tokio::pin!(run);
    let body = tokio::select! { biased;
        received=rx.recv()=>received.unwrap(),
        result=&mut run=>panic!("completed without indexing: {result}"),
    };
    let row = find_by_pmid(&pool, "42").await.unwrap().unwrap();
    assert_eq!(row.status, DocumentStatus::Pending);
    assert_eq!(
        body,
        json!({"documents":[{"document_id":row.id,"pages":[{"text":"Title 42\n\nEvidence","page":null,"section":"Abstract"}]}]})
    );
    assert_eq!(run.await, json!({"total":1,"indexed":1,"failed":0}));
    assert_eq!(
        find_by_pmid(&pool, "42").await.unwrap().unwrap().status,
        DocumentStatus::Indexed
    );
}

#[sqlx::test]
async fn query_counts_missing_and_matches_reordered_results_by_uuid(pool: MySqlPool) {
    let server = MockServer::start().await;
    let request = json!({"query":"aspirin","max_results":3});
    let ids = json!({"pmids":["1","2","3"]});
    post(&server, "/pubmed/resolve", request.clone(), ok(ids.clone())).await;
    post(
        &server,
        "/pubmed/fetch",
        ids,
        ok(json!({"documents":[article("1"),article("2")],"missing":["3"]})),
    )
    .await;
    Mock::given(path("/index")).respond_with(|r:&wiremock::Request|{
        let docs=&r.body_json::<Value>().unwrap()["documents"];
        ok(json!({"results":[{"document_id":docs[1]["document_id"],"status":"failed","error":"empty text"},indexed(&docs[0])]}))
    }).expect(1).mount(&server).await;
    assert_eq!(
        import(&pool, &server, request, StatusCode::OK).await,
        json!({"total":3,"indexed":1,"failed":2})
    );
    assert_eq!(
        find_by_pmid(&pool, "1").await.unwrap().unwrap().status,
        DocumentStatus::Indexed
    );
    let failed = find_by_pmid(&pool, "2").await.unwrap().unwrap();
    assert_eq!(failed.status, DocumentStatus::Failed);
    assert_eq!(failed.error.as_deref(), Some("empty text"));
    assert!(find_by_pmid(&pool, "3").await.unwrap().is_none());
}

#[sqlx::test]
async fn unavailable_index_leaves_no_pending_rows(pool: MySqlPool) {
    let server = MockServer::start().await;
    let request = mock_articles(&server, &["1", "2"]).await;
    Mock::given(path("/index"))
        .respond_with(ResponseTemplate::new(503))
        .expect(1)
        .mount(&server)
        .await;
    assert_eq!(
        import(&pool, &server, request, StatusCode::OK).await,
        json!({"total":2,"indexed":0,"failed":2})
    );
    for id in ["1", "2"] {
        let row = find_by_pmid(&pool, id).await.unwrap().unwrap();
        assert_eq!(row.status, DocumentStatus::Failed);
        assert!(row.error.unwrap().contains("503"));
    }
}

#[sqlx::test]
async fn bounds_python_calls_and_continues_after_failed_middle_fetch(pool: MySqlPool) {
    let server = MockServer::start().await;
    let ids: Vec<_> = (1..=450).map(|i| i.to_string()).collect();
    for (i, batch) in ids.chunks(200).enumerate() {
        let body = json!({"pmids":batch});
        post(&server, "/pubmed/resolve", body.clone(), ok(body.clone())).await;
        let reply = if i == 1 {
            ResponseTemplate::new(503)
        } else {
            let articles: Vec<_> = batch.iter().map(|id| article(id)).collect();
            ok(json!({"documents":articles,"missing":[]}))
        };
        post(&server, "/pubmed/fetch", body, reply).await;
    }
    Mock::given(path("/index"))
        .respond_with(|r: &wiremock::Request| {
            let body = r.body_json::<Value>().unwrap();
            let docs = body["documents"].as_array().unwrap();
            let results: Vec<_> = docs.iter().map(indexed).collect();
            ok(json!({"results":results}))
        })
        .expect(2)
        .mount(&server)
        .await;
    assert_eq!(
        import(&pool, &server, json!({"pmids":ids}), StatusCode::OK).await,
        json!({"total":450,"indexed":250,"failed":200})
    );
    assert!(find_by_pmid(&pool, "201").await.unwrap().is_none());
    assert_eq!(
        find_by_pmid(&pool, "450").await.unwrap().unwrap().status,
        DocumentStatus::Indexed
    );
}

#[sqlx::test]
async fn rejects_mixed_modes_before_calling_python(pool: MySqlPool) {
    let server = MockServer::start().await;
    let request = json!({"pmids":["1"],"query":"aspirin","max_results":1});
    import(&pool, &server, request, StatusCode::UNPROCESSABLE_ENTITY).await;
    assert!(server.received_requests().await.unwrap().is_empty());
}
