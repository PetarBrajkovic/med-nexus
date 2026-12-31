mod common;

use std::{
    fs,
    path::{Path, PathBuf},
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicU16, Ordering},
    },
};

use axum::{
    Router,
    body::{Body, to_bytes},
    http::{Method, Request, StatusCode, header},
};
use backend::{
    app_with_uploads, audit,
    db::pdf::{PdfSummary, SectionSummary, find_summary, save_summary},
    identity::Role,
};
use serde_json::{Value, json};
use sqlx::MySqlPool;
use tempfile::TempDir;
use tower::ServiceExt;
use uuid::Uuid;
use wiremock::{
    Mock, MockServer, ResponseTemplate,
    matchers::{method, path},
};

async fn request(
    api: &Router,
    method: Method,
    path: &str,
    origin: &str,
    body: Option<Value>,
    expected: StatusCode,
) -> Value {
    let mut req = Request::builder()
        .method(method.clone())
        .uri(path)
        .header(header::ORIGIN, origin);
    let body = match body {
        Some(body) => {
            req = req.header(header::CONTENT_TYPE, "application/json");
            Body::from(body.to_string())
        }
        None => Body::empty(),
    };
    let res = api.clone().oneshot(req.body(body).unwrap()).await.unwrap();
    assert_eq!(res.status(), expected, "{method} {path}");
    let body = to_bytes(res.into_body(), 4096).await.unwrap();
    if expected == StatusCode::NO_CONTENT {
        assert!(body.is_empty());
        Value::Null
    } else {
        serde_json::from_slice(&body).unwrap()
    }
}

async fn send(api: &Router, method: Method, path: &str, expected: StatusCode) -> Value {
    request(api, method, path, common::ORIGIN, None, expected).await
}

#[sqlx::test]
async fn enforces_admin_and_origin_and_promotes_the_existing_session(pool: MySqlPool) {
    let root = TempDir::new().unwrap();
    let api = app_with_uploads(
        common::state(pool.clone(), root.path(), "http://127.0.0.1:1"),
        root.path().into(),
    );
    let reader = common::signed_in(api.clone(), &pool, Role::User).await;
    let admin = common::signed_in(api.clone(), &pool, Role::Admin).await;
    let user_id: u64 = sqlx::query_scalar("SELECT id FROM users WHERE role = 'user'")
        .fetch_one(&pool)
        .await
        .unwrap();
    let promote = format!("/api/admin/users/{user_id}/promote");
    let delete = format!("/api/admin/documents/{}", Uuid::new_v4());

    for (method, path) in [
        (Method::GET, "/api/admin/users"),
        (Method::GET, "/api/admin/documents"),
        (Method::POST, &promote),
        (Method::DELETE, &delete),
    ] {
        let missing = send(&api, method.clone(), path, StatusCode::UNAUTHORIZED).await;
        assert_eq!(missing["error"]["code"], "unauthorized");
        let denied = send(&reader, method, path, StatusCode::FORBIDDEN).await;
        assert_eq!(
            denied,
            json!({"error":{"code":"forbidden","message":"Admin role required."}})
        );
    }
    for (method, path) in [(Method::POST, &promote), (Method::DELETE, &delete)] {
        let denied = request(
            &admin,
            method,
            path,
            "http://attacker.invalid",
            None,
            StatusCode::FORBIDDEN,
        )
        .await;
        assert_eq!(denied["error"]["code"], "untrusted_origin");
    }

    let users = send(&admin, Method::GET, "/api/admin/users", StatusCode::OK).await;
    assert_eq!(users["users"].as_array().unwrap().len(), 2);
    assert_eq!(
        users["users"][0],
        json!({
            "id": user_id.to_string(), "email": "fixture-user@example.org", "role": "user"
        })
    );
    send(
        &admin,
        Method::POST,
        "/api/admin/users/0/promote",
        StatusCode::NOT_FOUND,
    )
    .await;
    send(&admin, Method::POST, &promote, StatusCode::NO_CONTENT).await;
    let users = send(&reader, Method::GET, "/api/admin/users", StatusCode::OK).await;
    assert_eq!(users["users"][0]["role"], "admin");
    send(&admin, Method::POST, &promote, StatusCode::NO_CONTENT).await;
    let events = audit::list(&pool, 1, 20).await.unwrap().items;
    let [event] = events.as_slice() else {
        panic!("expected one promotion");
    };
    let actor_id =
        sqlx::query_scalar("SELECT id FROM users WHERE email = 'fixture-admin@example.org'")
            .fetch_one(&pool)
            .await
            .unwrap();
    assert_eq!(event.actor_user_id, Some(actor_id));
    assert_eq!(event.action, "user_promoted");
    assert_eq!(event.target_type.as_deref(), Some("user"));
    assert_eq!(event.target_id, Some(user_id.to_string()));
    assert_eq!(event.details, json!({}));
}

struct Pdf {
    id: Uuid,
    job: u64,
    path: PathBuf,
    summary: PdfSummary,
}

async fn pdf(pool: &MySqlPool, root: &Path, title: &str) -> Pdf {
    let id = Uuid::new_v4();
    let path = root.join(format!("{id}.pdf"));
    fs::write(&path, b"saved upload").unwrap();
    let job =
        sqlx::query("INSERT INTO ingest_jobs (kind, params, status) VALUES ('pdf', ?, 'queued')")
            .bind(sqlx::types::Json(json!({"document_id": id})))
            .execute(pool)
            .await
            .unwrap()
            .last_insert_id();
    sqlx::query("INSERT INTO documents (id, source, title, ingest_job_id, file_path) VALUES (?, 'pdf', ?, ?, ?)")
        .bind(id).bind(title).bind(job).bind(path.to_str().unwrap())
        .execute(pool).await.unwrap();
    let summary = PdfSummary {
        document_id: id,
        document_summary: format!("Summary of {title}"),
        section_summaries: vec![SectionSummary {
            title: "Methods".into(),
            summary: "Measured sleep duration.".into(),
        }],
    };
    save_summary(pool, &summary).await.unwrap();
    Pdf {
        id,
        job,
        path,
        summary,
    }
}

async fn set_job_status(pool: &MySqlPool, pdf: &Pdf, status: &str) {
    sqlx::query("UPDATE ingest_jobs SET status = ? WHERE id = ?")
        .bind(status)
        .bind(pdf.job)
        .execute(pool)
        .await
        .unwrap();
}

#[sqlx::test]
async fn deletion_retries_partial_failures_and_preserves_unrelated_evidence(pool: MySqlPool) {
    let root = TempDir::new().unwrap();
    let python = MockServer::start().await;
    let api = app_with_uploads(
        common::state(pool.clone(), root.path(), &python.uri()),
        root.path().into(),
    );
    let admin = common::signed_in(api.clone(), &pool, Role::Admin).await;
    let reader = common::signed_in(api, &pool, Role::User).await;
    let target = pdf(&pool, root.path(), "Target.pdf").await;
    let other = pdf(&pool, root.path(), "Other.pdf").await;
    let id = target.id;
    let delete = format!("/api/admin/documents/{id}");
    let failed_retry = format!("/api/imports/{}/retry", target.job);
    let pubmed_id = Uuid::new_v4();
    sqlx::query("INSERT INTO documents (id, title, source) VALUES (?, 'PubMed study', 'pubmed')")
        .bind(pubmed_id)
        .execute(&pool)
        .await
        .unwrap();
    let documents = send(&admin, Method::GET, "/api/admin/documents", StatusCode::OK).await;
    let listed = documents["documents"].as_array().unwrap();
    assert_eq!(listed.len(), 3);
    assert!(listed.contains(&json!({"id":id, "title":"Target.pdf", "source":"pdf"})));
    assert!(listed.contains(&json!({"id":pubmed_id, "title":"PubMed study", "source":"pubmed"})));

    let reply = Arc::new(AtomicU16::new(409));
    let target_indexed = Arc::new(AtomicBool::new(true));
    Mock::given(method("DELETE"))
        .and(path(format!("/documents/{id}")))
        .respond_with({
            let reply = reply.clone();
            let target_indexed = target_indexed.clone();
            move |_: &wiremock::Request| {
                let status = reply.load(Ordering::SeqCst);
                if status == 204 {
                    target_indexed.store(false, Ordering::SeqCst);
                }
                ResponseTemplate::new(status)
            }
        })
        .expect(6)
        .mount(&python)
        .await;
    Mock::given(method("POST")).and(path("/search"))
        .respond_with({
            let other = other.id;
            let target_indexed = target_indexed.clone();
            move |_: &wiremock::Request| {
                let mut chunks = vec![json!({"document_id":other,"chunk_index":0,"text":"Other verbatim evidence","score":0.9})];
                if target_indexed.load(Ordering::SeqCst) {
                    chunks.push(json!({"document_id":id,"chunk_index":0,"text":"Target evidence","score":0.8}));
                }
                ResponseTemplate::new(200).set_body_json(json!({"chunks":chunks}))
            }
        }).mount(&python).await;

    let search = || {
        request(
            &reader,
            Method::POST,
            "/api/search",
            common::ORIGIN,
            Some(json!({"query":"sleep", "top_k":8})),
            StatusCode::OK,
        )
    };
    assert_eq!(search().await["results"].as_array().unwrap().len(), 2);
    for status in ["queued", "running"] {
        set_job_status(&pool, &target, status).await;
        let busy = send(&admin, Method::DELETE, &delete, StatusCode::CONFLICT).await;
        assert_eq!(busy["error"]["code"], "job_running");
        assert!(target.path.is_file());
    }
    set_job_status(&pool, &target, "completed").await;
    assert_eq!(
        python
            .received_requests()
            .await
            .unwrap()
            .iter()
            .filter(|req| req.method.as_str() == "DELETE")
            .count(),
        0
    );

    let busy = send(&admin, Method::DELETE, &delete, StatusCode::CONFLICT).await;
    assert_eq!(busy["error"]["code"], "job_running");
    assert!(target.path.is_file());
    assert!(target_indexed.load(Ordering::SeqCst));
    assert_eq!(
        send(&admin, Method::GET, "/api/admin/documents", StatusCode::OK).await,
        documents
    );
    send(&reader, Method::POST, &failed_retry, StatusCode::NOT_FOUND).await;

    reply.store(503, Ordering::SeqCst);
    let unavailable = send(&admin, Method::DELETE, &delete, StatusCode::BAD_GATEWAY).await;
    assert_eq!(unavailable["error"]["code"], "ai_failure");
    assert!(target.path.is_file());
    assert!(target_indexed.load(Ordering::SeqCst));
    assert_eq!(
        find_summary(&pool, id).await.unwrap().unwrap(),
        target.summary
    );
    reply.store(200, Ordering::SeqCst);
    send(&admin, Method::DELETE, &delete, StatusCode::BAD_GATEWAY).await;
    assert!(target.path.is_file());

    fs::remove_file(&target.path).unwrap();
    fs::create_dir(&target.path).unwrap();
    reply.store(204, Ordering::SeqCst);
    let storage_error = send(
        &admin,
        Method::DELETE,
        &delete,
        StatusCode::INTERNAL_SERVER_ERROR,
    )
    .await;
    assert_eq!(
        storage_error["error"]["code"],
        "document_file_delete_failed"
    );
    assert!(!target_indexed.load(Ordering::SeqCst));
    assert_eq!(
        find_summary(&pool, id).await.unwrap().unwrap(),
        target.summary
    );
    assert_eq!(
        send(&admin, Method::GET, "/api/admin/documents", StatusCode::OK).await,
        documents
    );

    assert!(audit::list(&pool, 1, 20).await.unwrap().items.is_empty());
    fs::remove_dir(&target.path).unwrap();
    fs::write(&target.path, b"saved upload").unwrap();
    sqlx::query("RENAME TABLE audit_log TO unavailable_audit_log")
        .execute(&pool)
        .await
        .unwrap();
    let error = send(
        &admin,
        Method::DELETE,
        &delete,
        StatusCode::INTERNAL_SERVER_ERROR,
    )
    .await;
    assert_eq!(error["error"]["code"], "internal_error");
    assert!(!target.path.exists());
    assert_eq!(
        find_summary(&pool, id).await.unwrap().unwrap(),
        target.summary
    );
    sqlx::query("RENAME TABLE unavailable_audit_log TO audit_log")
        .execute(&pool)
        .await
        .unwrap();
    for _ in 0..2 {
        send(&admin, Method::DELETE, &delete, StatusCode::NO_CONTENT).await;
    }
    let events = audit::list(&pool, 1, 20).await.unwrap().items;
    assert_eq!(events.len(), 1);
    assert_eq!(events[0].action, "document_deleted");
    assert!(!target.path.exists());
    assert!(find_summary(&pool, id).await.unwrap().is_none());
    let sections: i64 =
        sqlx::query_scalar("SELECT COUNT(*) FROM section_summaries WHERE document_id = ?")
            .bind(id)
            .fetch_one(&pool)
            .await
            .unwrap();
    assert_eq!(sections, 0);
    let documents = send(&admin, Method::GET, "/api/admin/documents", StatusCode::OK).await;
    assert_eq!(documents["documents"].as_array().unwrap().len(), 2);
    assert_eq!(
        find_summary(&pool, other.id).await.unwrap().unwrap(),
        other.summary
    );
    assert_eq!(fs::read(&other.path).unwrap(), b"saved upload");
    let results = search().await;
    assert_eq!(results["results"].as_array().unwrap().len(), 1);
    assert_eq!(results["results"][0]["document_id"], json!(other.id));
    assert_eq!(results["results"][0]["text"], "Other verbatim evidence");
}

#[sqlx::test]
async fn pubmed_retry_cannot_reindex_a_document_pending_deletion(pool: MySqlPool) {
    let root = TempDir::new().unwrap();
    let python = MockServer::start().await;
    let state = common::state(pool.clone(), root.path(), &python.uri());
    let admin = common::signed_in(
        app_with_uploads(state, root.path().into()),
        &pool,
        Role::Admin,
    )
    .await;
    let job = sqlx::query("INSERT INTO ingest_jobs (kind, params, status, total, failed) VALUES ('pubmed', ?, 'completed', 1, 1)")
        .bind(sqlx::types::Json(json!({"pmids":["123"]})))
        .execute(&pool).await.unwrap().last_insert_id();
    let id = Uuid::new_v4();
    sqlx::query("INSERT INTO documents (id, source, title, status, pmid, ingest_job_id) VALUES (?, 'pubmed', 'Target', 'failed', '123', ?)")
        .bind(id).bind(job).execute(&pool).await.unwrap();
    let delete = format!("/api/admin/documents/{id}");

    let remote = format!("/documents/{id}");
    let outage = Mock::given(method("DELETE"))
        .and(path(remote.clone()))
        .respond_with(ResponseTemplate::new(503))
        .expect(1)
        .mount_as_scoped(&python)
        .await;
    send(&admin, Method::DELETE, &delete, StatusCode::BAD_GATEWAY).await;
    drop(outage);
    send(
        &admin,
        Method::POST,
        &format!("/api/imports/{job}/retry"),
        StatusCode::ACCEPTED,
    )
    .await;
    let imported = request(
        &admin,
        Method::POST,
        "/api/imports/pubmed",
        common::ORIGIN,
        Some(json!({"pmids":["123"]})),
        StatusCode::ACCEPTED,
    )
    .await;
    let new_job = imported["job_id"].as_u64().unwrap();
    tokio::time::timeout(std::time::Duration::from_secs(5), async {
        for (id, skipped) in [(job, 0), (new_job, 1)] {
            loop {
                let status = send(
                    &admin,
                    Method::GET,
                    &format!("/api/imports/{id}"),
                    StatusCode::OK,
                )
                .await;
                if status["status"] == "completed" {
                    assert_eq!(status["indexed"], 0);
                    assert_eq!(status["skipped"], skipped);
                    assert_eq!(status["failed"], 1 - skipped);
                    break;
                }
                tokio::time::sleep(std::time::Duration::from_millis(20)).await;
            }
        }
    })
    .await
    .unwrap();
    assert_eq!(python.received_requests().await.unwrap().len(), 1);

    Mock::given(method("DELETE"))
        .and(path(remote))
        .respond_with(ResponseTemplate::new(204))
        .expect(1)
        .mount(&python)
        .await;
    send(&admin, Method::DELETE, &delete, StatusCode::NO_CONTENT).await;
    assert!(
        backend::db::documents::find_by_pmid(&pool, "123")
            .await
            .unwrap()
            .is_none()
    );
}
