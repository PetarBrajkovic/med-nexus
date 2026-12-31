mod common;

use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use backend::{
    app, audit,
    db::documents::{DocumentStatus, find_by_pmid},
    identity::Role,
};
use serde_json::{Value, json};
use sqlx::MySqlPool;
use std::{path::Path, time::Duration};
use tower::ServiceExt;
use wiremock::{
    Mock, MockServer, ResponseTemplate,
    matchers::{body_json, method, path},
};

async fn router(pool: &MySqlPool, server: &MockServer) -> axum::Router {
    let state = common::state(pool.clone(), Path::new("."), &server.uri());
    common::signed_in(app(state), pool, Role::Admin).await
}

async fn import(
    pool: &MySqlPool,
    server: &MockServer,
    request: Value,
    status: StatusCode,
) -> Value {
    let req = Request::post("/api/imports/pubmed")
        .header("content-type", "application/json")
        .body(Body::from(request.to_string()))
        .unwrap();
    send(router(pool, server).await, req, status).await
}

async fn send(router: axum::Router, req: Request<Body>, status: StatusCode) -> Value {
    let response = router.oneshot(req).await.unwrap();
    assert_eq!(response.status(), status);
    serde_json::from_slice(&to_bytes(response.into_body(), 4096).await.unwrap()).unwrap()
}

async fn start(pool: &MySqlPool, server: &MockServer, request: Value) -> u64 {
    let body = import(pool, server, request, StatusCode::ACCEPTED).await;
    let id = body["job_id"].as_u64().unwrap();
    assert_eq!(body, json!({"job_id":id}));
    id
}

async fn poll(router: &axum::Router, id: &str, status: StatusCode) -> Value {
    let req = Request::get(format!("/api/imports/{id}"))
        .body(Body::empty())
        .unwrap();
    send(router.clone(), req, status).await
}

async fn finished(api: &axum::Router, id: u64, expected: &str) -> Value {
    tokio::time::timeout(Duration::from_secs(15), async {
        loop {
            let job = poll(api, &id.to_string(), StatusCode::OK).await;
            if job["status"] != "running" {
                assert_eq!(job["status"], expected);
                assert!(job["finished_at"].is_string());
                return job;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("job stuck running")
}

async fn completed(pool: &MySqlPool, server: &MockServer, request: Value) -> Value {
    let id = start(pool, server, request).await;
    let job = finished(&router(pool, server).await, id, "completed").await;
    json!({"total":job["total"],"indexed":job["indexed"],"failed":job["failed"]})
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
                .set_delay(Duration::from_millis(500))
        })
        .expect(1)
        .mount(&server)
        .await;
    let id = start(&pool, &server, request.clone()).await;
    let api = router(&pool, &server).await;
    let body = tokio::time::timeout(Duration::from_secs(5), rx.recv())
        .await
        .unwrap()
        .unwrap();
    let job = poll(&api, &id.to_string(), StatusCode::OK).await;
    assert!(job["started_at"].is_string());
    assert_eq!(
        job,
        json!({"id":id,"kind":"pubmed","status":"running","total":1,
        "indexed":0,"failed":0,"skipped":0,"started_at":job["started_at"],"finished_at":null})
    );
    let params: sqlx::types::Json<Value> =
        sqlx::query_scalar("SELECT params FROM ingest_jobs WHERE id = ?")
            .bind(id)
            .fetch_one(&pool)
            .await
            .unwrap();
    assert_eq!(params.0, request);
    let actor: String = sqlx::query_scalar(
        "SELECT email FROM users JOIN ingest_jobs ON users.id = started_by WHERE ingest_jobs.id = ?",
    )
    .bind(id)
    .fetch_one(&pool)
    .await
    .unwrap();
    assert_eq!(actor, "fixture-admin@example.org");
    let linked: u64 = sqlx::query_scalar("SELECT ingest_job_id FROM documents WHERE pmid = '42'")
        .fetch_one(&pool)
        .await
        .unwrap();
    assert_eq!(linked, id);
    let row = find_by_pmid(&pool, "42").await.unwrap().unwrap();
    assert_eq!(row.status, DocumentStatus::Pending);
    assert_eq!(
        body,
        json!({"documents":[{"document_id":row.id,"pages":[{"text":"Title 42\n\nEvidence","page":null,"section":"Abstract"}]}]})
    );
    let done = finished(&api, id, "completed").await;
    assert_eq!(done["indexed"], 1);
    assert_eq!(done["failed"], 0);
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
    let id = start(&pool, &server, request).await;
    let job = finished(&router(&pool, &server).await, id, "completed").await;
    assert_eq!(
        json!({"total":job["total"],"indexed":job["indexed"],"failed":job["failed"]}),
        json!({"total":3,"indexed":1,"failed":2})
    );
    let events = audit::list(&pool, 1, 20).await.unwrap().items;
    let [event] = events.as_slice() else {
        panic!("expected one import");
    };
    let actor_id = sqlx::query_scalar("SELECT id FROM users WHERE role = 'admin'")
        .fetch_one(&pool)
        .await
        .unwrap();
    assert_eq!(event.actor_user_id, Some(actor_id));
    assert_eq!(event.action, "pubmed_imported");
    assert_eq!(event.target_type.as_deref(), Some("ingest_job"));
    assert_eq!(event.target_id, Some(id.to_string()));
    assert_eq!(event.details, json!({}));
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
async fn only_the_first_requested_article_per_pmid_is_indexed(pool: MySqlPool) {
    let server = MockServer::start().await;
    let request = json!({"pmids":["3","1","3","2"]});
    let ids = json!({"pmids":["3","1","2"]});
    post(&server, "/pubmed/resolve", ids.clone(), ok(ids.clone())).await;
    let mut duplicate = article("1");
    duplicate["title"] = json!("Duplicate");
    post(
        &server,
        "/pubmed/fetch",
        ids,
        ok(json!({
            "documents":[article("1"),article("9"),duplicate,article("3")],"missing":["2"]
        })),
    )
    .await;
    successful_index(&server).await;
    assert_eq!(
        completed(&pool, &server, request).await,
        json!({"total":3,"indexed":2,"failed":1})
    );
    assert_eq!(
        find_by_pmid(&pool, "1").await.unwrap().unwrap().title,
        "Title 1"
    );
    assert!(find_by_pmid(&pool, "9").await.unwrap().is_none());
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
        completed(&pool, &server, request).await,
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
        let mut reply = ok(body.clone());
        if i == 2 {
            reply = reply.set_delay(Duration::from_millis(500));
        }
        post(&server, "/pubmed/resolve", body.clone(), reply).await;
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
    let id = start(&pool, &server, json!({"pmids":ids})).await;
    let api = router(&pool, &server).await;
    tokio::time::timeout(Duration::from_secs(10), async {
        loop {
            let job = poll(&api, &id.to_string(), StatusCode::OK).await;
            assert_eq!(job["status"], "running");
            if job["failed"] == 200 {
                assert_eq!(job["total"], 450);
                assert_eq!(job["indexed"], 200);
                break;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("missing progress after the failed batch");
    let done = finished(&api, id, "completed").await;
    assert_eq!(done["total"], 450);
    assert_eq!(done["indexed"], 250);
    assert_eq!(done["failed"], 200);
    assert!(find_by_pmid(&pool, "201").await.unwrap().is_none());
    assert_eq!(
        find_by_pmid(&pool, "450").await.unwrap().unwrap().status,
        DocumentStatus::Indexed
    );
}

#[sqlx::test]
async fn rejects_invalid_requests_before_creating_a_job_or_calling_python(pool: MySqlPool) {
    let server = MockServer::start().await;
    for request in [
        json!({"pmids":["1"],"query":"aspirin","max_results":1}),
        json!({"pmids":[]}),
        json!({"query":"aspirin","max_results":1,"similar_per_pmid":0}),
        json!({"pmids":["1"],"similar_per_pmid":-1}),
        json!({"pmids":["1"],"similar_per_pmid":1.5}),
        json!({"pmids":["1"],"similar_per_pmid":"2"}),
        json!({"pmids":["1"],"similar_per_pmid":null}),
        json!({"pmids":["1"],"similar_per_pmid":4294967296_u64}),
    ] {
        let error = import(&pool, &server, request, StatusCode::UNPROCESSABLE_ENTITY).await;
        assert_eq!(error["error"]["code"], "bad_request");
    }
    let count: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM ingest_jobs")
        .fetch_one(&pool)
        .await
        .unwrap();
    assert_eq!(count, 0);
    assert!(server.received_requests().await.unwrap().is_empty());
}

#[sqlx::test]
async fn distinguishes_invalid_and_unknown_job_ids(pool: MySqlPool) {
    let server = MockServer::start().await;
    let api = router(&pool, &server).await;
    let invalid = poll(&api, "hello", StatusCode::UNPROCESSABLE_ENTITY).await;
    assert_eq!(invalid["error"]["code"], "bad_request");
    let missing = poll(&api, "999", StatusCode::NOT_FOUND).await;
    assert_eq!(missing["error"]["code"], "not_found");
}

#[sqlx::test]
async fn query_resolution_error_interrupts_an_accepted_job(pool: MySqlPool) {
    let server = MockServer::start().await;
    let request = json!({"query":"aspirin","max_results":5});
    post(
        &server,
        "/pubmed/resolve",
        request.clone(),
        ResponseTemplate::new(503),
    )
    .await;
    let id = start(&pool, &server, request).await;
    let api = router(&pool, &server).await;
    let job = finished(&api, id, "interrupted").await;
    assert_eq!(job["total"], 0);
    assert_eq!(job["indexed"], 0);
    assert_eq!(job["failed"], 0);
    let error = retry(&api, id, StatusCode::CONFLICT).await;
    assert_eq!(error["error"]["code"], "import_unresolved");
    assert!(
        error["error"]["message"]
            .as_str()
            .unwrap()
            .contains("new import")
    );
    assert_eq!(poll(&api, &id.to_string(), StatusCode::OK).await, job);
    assert_eq!(server.received_requests().await.unwrap().len(), 1);
}

#[sqlx::test]
async fn resolved_empty_query_can_be_retried_without_work(pool: MySqlPool) {
    let server = MockServer::start().await;
    let api = router(&pool, &server).await;
    let request = json!({"query":"aspirin","max_results":5});
    post(
        &server,
        "/pubmed/resolve",
        request.clone(),
        ok(json!({"pmids":[]})),
    )
    .await;
    let id = start(&pool, &server, request).await;
    assert_eq!(finished(&api, id, "completed").await["total"], 0);
    retry(&api, id, StatusCode::ACCEPTED).await;
    let job = finished(&api, id, "completed").await;
    assert_eq!(server.received_requests().await.unwrap().len(), 1);
    assert_eq!(job["total"], 0);
    assert_eq!(job["indexed"], 0);
    assert_eq!(job["failed"], 0);
}

async fn retry(api: &axum::Router, id: u64, status: StatusCode) -> Value {
    let req = Request::post(format!("/api/imports/{id}/retry"))
        .body(Body::empty())
        .unwrap();
    send(api.clone(), req, status).await
}

async fn successful_index(server: &MockServer) {
    Mock::given(path("/index"))
        .respond_with(|r: &wiremock::Request| {
            let body = r.body_json::<Value>().unwrap();
            let results: Vec<_> = body["documents"]
                .as_array()
                .unwrap()
                .iter()
                .map(indexed)
                .collect();
            ok(json!({"results":results}))
        })
        .expect(1)
        .mount(server)
        .await;
}

#[sqlx::test]
async fn reimport_skips_indexed_and_retry_is_a_no_op(pool: MySqlPool) {
    let server = MockServer::start().await;
    let api = router(&pool, &server).await;
    let request = mock_articles(&server, &["11", "12"]).await;
    successful_index(&server).await;
    let first = start(&pool, &server, request.clone()).await;
    let original = finished(&api, first, "completed").await;
    assert_eq!(original["indexed"], 2);
    let second = start(&pool, &server, request).await;
    let job = finished(&api, second, "completed").await;
    assert_eq!(job["total"], 2);
    assert_eq!(job["skipped"], 2);
    assert_eq!(job["indexed"], 0);
    assert_eq!(job["failed"], 0);
    for id in [first, second] {
        assert_eq!(
            retry(&api, id, StatusCode::ACCEPTED).await,
            json!({"job_id":id})
        );
        let done = finished(&api, id, "completed").await;
        assert_eq!(done["indexed"], if id == first { 2 } else { 0 });
        assert_eq!(done["skipped"], if id == first { 0 } else { 2 });
        assert_eq!(done["failed"], 0);
    }
    assert_eq!(server.received_requests().await.unwrap().len(), 3);
}

#[sqlx::test]
async fn reimport_reuses_failed_uuid_and_transfers_job_link(pool: MySqlPool) {
    let server = MockServer::start().await;
    let request = mock_articles(&server, &["42"]).await;
    Mock::given(path("/index"))
        .respond_with(ResponseTemplate::new(503))
        .expect(1)
        .mount(&server)
        .await;
    let failed = completed(&pool, &server, request).await;
    assert_eq!(failed["failed"], 1);
    let row = find_by_pmid(&pool, "42").await.unwrap().unwrap();
    assert_eq!(row.status, DocumentStatus::Failed);
    server.verify().await;
    server.reset().await;
    let request = mock_articles(&server, &["42"]).await;
    successful_index(&server).await;
    let id = start(&pool, &server, request).await;
    let done = finished(&router(&pool, &server).await, id, "completed").await;
    assert_eq!(done["indexed"], 1);
    assert_eq!(done["failed"], 0);
    let requests = server.received_requests().await.unwrap();
    let body = requests.last().unwrap().body_json::<Value>().unwrap();
    assert_eq!(body["documents"][0]["document_id"], json!(row.id));
    let saved = find_by_pmid(&pool, "42").await.unwrap().unwrap();
    assert_eq!(saved.id, row.id);
    assert_eq!(saved.status, DocumentStatus::Indexed);
    assert_eq!(saved.error, None);
    let linked: u64 = sqlx::query_scalar("SELECT ingest_job_id FROM documents WHERE id = ?")
        .bind(row.id)
        .fetch_one(&pool)
        .await
        .unwrap();
    assert_eq!(linked, id);
}

#[sqlx::test]
async fn restart_and_retry_recovers_only_linked_failed_and_pending_rows(pool: MySqlPool) {
    let server = MockServer::start().await;
    let api = router(&pool, &server).await;
    sqlx::query(
        "INSERT INTO ingest_jobs (id, kind, params, total, skipped, failed) VALUES
        (1, 'pubmed', '{}', 4, 1, 1), (2, 'pubmed', '{}', 1, 0, 0)",
    )
    .execute(&pool)
    .await
    .unwrap();
    sqlx::query(
        "INSERT INTO documents (id, source, title, status, pmid, ingest_job_id) VALUES
        (UUID_TO_BIN(UUID()), 'pubmed', 'Title 1', 'indexed', '1', 1),
        (UUID_TO_BIN(UUID()), 'pubmed', 'Title 2', 'failed', '2', 1),
        (UUID_TO_BIN(UUID()), 'pubmed', 'Title 3', 'pending', '3', 1),
        (UUID_TO_BIN(UUID()), 'pubmed', 'Title 4', 'pending', '4', 2)",
    )
    .execute(&pool)
    .await
    .unwrap();
    let failed = find_by_pmid(&pool, "2").await.unwrap().unwrap();
    let pending = find_by_pmid(&pool, "3").await.unwrap().unwrap();
    let conflict = retry(&api, 1, StatusCode::CONFLICT).await;
    assert_eq!(conflict["error"]["code"], "job_running");
    assert!(conflict["error"]["message"].is_string());
    assert_eq!(
        retry(&api, 999, StatusCode::NOT_FOUND).await["error"]["code"],
        "not_found"
    );
    assert_eq!(backend::db::interrupt_running(&pool).await.unwrap(), 2);
    assert_eq!(backend::db::interrupt_running(&pool).await.unwrap(), 0);
    finished(&api, 1, "interrupted").await;
    post(
        &server,
        "/pubmed/fetch",
        json!({"pmids":["2","3"]}),
        ok(json!({"documents":[article("2"),article("3")],"missing":[]})),
    )
    .await;
    successful_index(&server).await;
    assert_eq!(
        retry(&api, 1, StatusCode::ACCEPTED).await,
        json!({"job_id":1})
    );
    let job = finished(&api, 1, "completed").await;
    assert_eq!(job["total"], 4);
    assert_eq!(job["indexed"], 3);
    assert_eq!(job["failed"], 0);
    assert_eq!(job["skipped"], 1);
    let requests = server.received_requests().await.unwrap();
    assert_eq!(requests.len(), 2);
    let body = requests[1].body_json::<Value>().unwrap();
    assert_eq!(body["documents"][0]["document_id"], json!(failed.id));
    assert_eq!(body["documents"][1]["document_id"], json!(pending.id));
    finished(&api, 2, "interrupted").await;
    assert_eq!(
        find_by_pmid(&pool, "4").await.unwrap().unwrap().status,
        DocumentStatus::Pending
    );
}

#[sqlx::test]
async fn retry_fetch_failure_keeps_the_row_retryable_without_double_counting(pool: MySqlPool) {
    let server = MockServer::start().await;
    let api = router(&pool, &server).await;
    let request = mock_articles(&server, &["42"]).await;
    Mock::given(path("/index"))
        .respond_with(ResponseTemplate::new(503))
        .expect(1)
        .mount(&server)
        .await;
    let id = start(&pool, &server, request.clone()).await;
    assert_eq!(finished(&api, id, "completed").await["failed"], 1);
    server.verify().await;
    server.reset().await;
    post(
        &server,
        "/pubmed/fetch",
        request.clone(),
        ResponseTemplate::new(503),
    )
    .await;
    retry(&api, id, StatusCode::ACCEPTED).await;
    let failed = finished(&api, id, "completed").await;
    assert_eq!(failed["failed"], 1);
    assert_eq!(failed["indexed"], 0);
    let row = find_by_pmid(&pool, "42").await.unwrap().unwrap();
    assert_eq!(row.status, DocumentStatus::Failed);
    assert!(row.error.unwrap().contains("/pubmed/fetch"));
    server.verify().await;
    server.reset().await;
    post(
        &server,
        "/pubmed/fetch",
        request,
        ok(json!({"documents":[article("42")],"missing":[]})),
    )
    .await;
    successful_index(&server).await;
    retry(&api, id, StatusCode::ACCEPTED).await;
    let done = finished(&api, id, "completed").await;
    assert_eq!(done["failed"], 0);
    assert_eq!(done["indexed"], 1);
}

#[sqlx::test]
async fn interrupted_mixed_batch_preserves_skips_on_retry(pool: MySqlPool) {
    let server = MockServer::start().await;
    let api = router(&pool, &server).await;
    let request = mock_articles(&server, &["1"]).await;
    successful_index(&server).await;
    assert_eq!(completed(&pool, &server, request).await["indexed"], 1);
    server.verify().await;
    server.reset().await;

    sqlx::query(
        "ALTER TABLE documents ADD CONSTRAINT interrupt_index
         CHECK (pmid <> '2' OR status = 'pending')",
    )
    .execute(&pool)
    .await
    .unwrap();
    let work = mock_articles(&server, &["2"]).await;
    successful_index(&server).await;
    let id = start(&pool, &server, json!({"pmids":["1","2"]})).await;
    let stopped = finished(&api, id, "interrupted").await;
    let pending = find_by_pmid(&pool, "2").await.unwrap().unwrap();
    assert_eq!(pending.status, DocumentStatus::Pending);
    assert_eq!(stopped["skipped"], 1);
    server.verify().await;
    server.reset().await;

    sqlx::query("ALTER TABLE documents DROP CHECK interrupt_index")
        .execute(&pool)
        .await
        .unwrap();
    post(
        &server,
        "/pubmed/fetch",
        work,
        ok(json!({"documents":[article("2")],"missing":[]})),
    )
    .await;
    successful_index(&server).await;
    retry(&api, id, StatusCode::ACCEPTED).await;
    let done = finished(&api, id, "completed").await;
    assert_eq!(done["total"], 2);
    assert_eq!(done["indexed"], 1);
    assert_eq!(done["skipped"], 1);
    assert_eq!(done["failed"], 0);
    let saved = find_by_pmid(&pool, "2").await.unwrap().unwrap();
    assert_eq!(saved.id, pending.id);
    assert_eq!(saved.status, DocumentStatus::Indexed);
}

#[sqlx::test]
async fn expands_indexed_seeds_and_retries_only_failed_related_articles(pool: MySqlPool) {
    let server = MockServer::start().await;
    let api = router(&pool, &server).await;
    let mut seed = mock_articles(&server, &["1"]).await;
    seed["similar_per_pmid"] = json!(0);
    successful_index(&server).await;
    assert_eq!(completed(&pool, &server, seed).await["indexed"], 1);
    server.verify().await;
    server.reset().await;

    let request = json!({"pmids":["1"],"similar_per_pmid":1});
    post(
        &server,
        "/pubmed/resolve",
        request.clone(),
        ok(json!({"pmids":["1","2"]})),
    )
    .await;
    let related = json!({"pmids":["2"]});
    let reply = ok(json!({"documents":[article("2")],"missing":[]}));
    post(&server, "/pubmed/fetch", related.clone(), reply.clone()).await;
    Mock::given(path("/index"))
        .respond_with(ResponseTemplate::new(503))
        .expect(1)
        .mount(&server)
        .await;
    let id = start(&pool, &server, request).await;
    let job = finished(&api, id, "completed").await;
    assert_eq!(job["total"], 2);
    assert_eq!(job["skipped"], 1);
    assert_eq!(job["failed"], 1);
    assert_eq!(job["indexed"], 0);
    let failed = find_by_pmid(&pool, "2").await.unwrap().unwrap();
    assert_eq!(failed.status, DocumentStatus::Failed);
    server.verify().await;
    server.reset().await;

    post(&server, "/pubmed/fetch", related, reply).await;
    successful_index(&server).await;
    retry(&api, id, StatusCode::ACCEPTED).await;
    let done = finished(&api, id, "completed").await;
    assert_eq!(done["total"], 2);
    assert_eq!(done["skipped"], 1);
    assert_eq!(done["failed"], 0);
    assert_eq!(done["indexed"], 1);
    let saved = find_by_pmid(&pool, "2").await.unwrap().unwrap();
    assert_eq!(saved.id, failed.id);
    assert_eq!(saved.status, DocumentStatus::Indexed);
    assert_eq!(server.received_requests().await.unwrap().len(), 2);
}

#[sqlx::test]
async fn deduplicates_expansion_across_seed_batches_before_bounded_fetches(pool: MySqlPool) {
    let server = MockServer::start().await;
    let ids: Vec<_> = (1..=203).map(|i| i.to_string()).collect();
    let mut seeds = ids[..201].to_vec();
    seeds.insert(1, "1".into());
    post(
        &server,
        "/pubmed/resolve",
        json!({"pmids":&ids[..200],"similar_per_pmid":2}),
        ok(json!({"pmids":&ids[..202]})),
    )
    .await;
    post(
        &server,
        "/pubmed/resolve",
        json!({"pmids":["201"],"similar_per_pmid":2}),
        ok(json!({"pmids":["201","202","203"]})),
    )
    .await;
    post(
        &server,
        "/pubmed/fetch",
        json!({"pmids":&ids[..200]}),
        ok(json!({"documents":[],"missing":&ids[..200]})),
    )
    .await;
    post(
        &server,
        "/pubmed/fetch",
        json!({"pmids":["201","202","203"]}),
        ok(json!({"documents":[article("201"),article("202"),article("203")],"missing":[]})),
    )
    .await;
    successful_index(&server).await;
    let request = json!({"pmids":seeds,"similar_per_pmid":2});
    let result = completed(&pool, &server, request).await;
    assert_eq!(result, json!({"total":203,"indexed":3,"failed":200}));
    let calls = server.received_requests().await.unwrap();
    assert_eq!(calls.len(), 5);
    assert_eq!(calls[1].url.path(), "/pubmed/resolve");
}

#[sqlx::test]
async fn failed_expansion_discards_earlier_batches_and_requires_new_import(pool: MySqlPool) {
    let server = MockServer::start().await;
    let api = router(&pool, &server).await;
    let ids: Vec<_> = (1..=201).map(|i| i.to_string()).collect();
    post(
        &server,
        "/pubmed/resolve",
        json!({"pmids":&ids[..200],"similar_per_pmid":1}),
        ok(json!({"pmids":ids})),
    )
    .await;
    post(
        &server,
        "/pubmed/resolve",
        json!({"pmids":["201"],"similar_per_pmid":1}),
        ResponseTemplate::new(503),
    )
    .await;
    let id = start(&pool, &server, json!({"pmids":ids,"similar_per_pmid":1})).await;
    let job = finished(&api, id, "interrupted").await;
    for field in ["total", "indexed", "failed", "skipped"] {
        assert_eq!(job[field], 0);
    }
    let error = retry(&api, id, StatusCode::CONFLICT).await;
    assert_eq!(error["error"]["code"], "import_unresolved");
    assert_eq!(server.received_requests().await.unwrap().len(), 2);
}

#[sqlx::test]
async fn expansion_without_the_requested_seeds_interrupts_before_fetch(pool: MySqlPool) {
    let server = MockServer::start().await;
    let request = json!({"pmids":["1","2"],"similar_per_pmid":1});
    post(
        &server,
        "/pubmed/resolve",
        request.clone(),
        ok(json!({"pmids":["1","3"]})),
    )
    .await;
    let id = start(&pool, &server, request).await;
    let job = finished(&router(&pool, &server).await, id, "interrupted").await;
    assert_eq!(job["total"], 0);
    assert_eq!(server.received_requests().await.unwrap().len(), 1);
}
