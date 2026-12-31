mod common;

use axum::{
    Router,
    body::{Body, to_bytes},
    http::{Method, Request, StatusCode, header},
};
use backend::{
    app, audit,
    history::{HistoryKind, append},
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
    body: Option<Value>,
    expected: StatusCode,
) -> Value {
    let mut request = Request::builder()
        .method(method.clone())
        .uri(path)
        .header(header::ORIGIN, common::ORIGIN);
    let body = match body {
        Some(body) => {
            request = request.header(header::CONTENT_TYPE, "application/json");
            Body::from(body.to_string())
        }
        None => Body::empty(),
    };
    let response = api
        .clone()
        .oneshot(request.body(body).unwrap())
        .await
        .unwrap();
    assert_eq!(response.status(), expected, "{method} {path}");
    assert_eq!(response.headers()[header::CACHE_CONTROL], "no-store");
    let body = to_bytes(response.into_body(), 8192).await.unwrap();
    if expected == StatusCode::NO_CONTENT {
        assert!(body.is_empty());
        Value::Null
    } else {
        serde_json::from_slice(&body).unwrap()
    }
}

async fn get(api: &Router, path: &str, expected: StatusCode) -> Value {
    request(api, Method::GET, path, None, expected).await
}

async fn owner_id(pool: &MySqlPool, role: Role) -> u64 {
    sqlx::query_scalar("SELECT id FROM users WHERE role = ?")
        .bind(role)
        .fetch_one(pool)
        .await
        .unwrap()
}

#[sqlx::test]
async fn history_is_owner_only_even_for_admin_and_deletes_only_the_requested_entry(
    pool: MySqlPool,
) {
    let root = TempDir::new().unwrap();
    let api = app(common::state(
        pool.clone(),
        root.path(),
        "http://127.0.0.1:1",
    ));
    let owner = common::signed_in(api.clone(), &pool, Role::User).await;
    let admin = common::signed_in(api.clone(), &pool, Role::Admin).await;
    let user_id = owner_id(&pool, Role::User).await;
    let admin_id = owner_id(&pool, Role::Admin).await;
    let empty = json!({"items": [], "has_more": false});
    assert_eq!(get(&owner, "/api/history", StatusCode::OK).await, empty);

    let response = json!({"results": []});
    let id = append(
        &pool,
        user_id,
        HistoryKind::Search,
        "owner query",
        false,
        &response,
    )
    .await
    .unwrap();
    let other = append(
        &pool,
        admin_id,
        HistoryKind::Search,
        "admin query",
        false,
        &response,
    )
    .await
    .unwrap();
    let detail = format!("/api/history/{id}");
    let other_detail = format!("/api/history/{other}");
    for (method, path) in [
        (Method::GET, "/api/history"),
        (Method::GET, &detail),
        (Method::DELETE, &detail),
    ] {
        let denied = request(&api, method, path, None, StatusCode::UNAUTHORIZED).await;
        assert_eq!(denied["error"]["code"], "unauthorized");
    }

    let missing = get(&owner, "/api/history/not-an-id", StatusCode::NOT_FOUND).await;
    assert_eq!(missing["error"]["code"], "not_found");
    for (nonowner, path) in [(&admin, &detail), (&owner, &other_detail)] {
        for method in [Method::GET, Method::DELETE] {
            assert_eq!(
                request(nonowner, method, path, None, StatusCode::NOT_FOUND).await,
                missing
            );
        }
    }
    for (session, id) in [(&admin, &other), (&owner, &id)] {
        let page = get(session, "/api/history?page_size=1", StatusCode::OK).await;
        assert_eq!(page["items"].as_array().unwrap().len(), 1);
        assert_eq!(page["items"][0]["id"], *id);
        assert_eq!(page["has_more"], false);
    }

    request(
        &owner,
        Method::DELETE,
        &detail,
        None,
        StatusCode::NO_CONTENT,
    )
    .await;
    assert_eq!(get(&owner, "/api/history", StatusCode::OK).await, empty);
    for method in [Method::GET, Method::DELETE] {
        assert_eq!(
            request(&owner, method, &detail, None, StatusCode::NOT_FOUND).await,
            missing
        );
    }
    assert_eq!(
        get(&admin, &other_detail, StatusCode::OK).await["response"],
        response
    );
}

#[sqlx::test]
async fn history_pages_by_timestamp_then_numeric_id_and_rejects_bad_paging(pool: MySqlPool) {
    let root = TempDir::new().unwrap();
    let api = app(common::state(
        pool.clone(),
        root.path(),
        "http://127.0.0.1:1",
    ));
    let owner = common::signed_in(api, &pool, Role::User).await;
    let user_id = owner_id(&pool, Role::User).await;
    let mut ids = Vec::new();
    for _ in 0..21 {
        ids.push(
            append(
                &pool,
                user_id,
                HistoryKind::Search,
                "query",
                false,
                &json!({"results": []}),
            )
            .await
            .unwrap(),
        );
    }
    let newest = ids.remove(0);
    sqlx::query("UPDATE search_history SET created_at = '2026-12-25 12:00:00'")
        .execute(&pool)
        .await
        .unwrap();
    sqlx::query("UPDATE search_history SET created_at = '2026-12-26 12:00:00' WHERE id = ?")
        .bind(newest.parse::<u64>().unwrap())
        .execute(&pool)
        .await
        .unwrap();
    ids.reverse();
    ids.insert(0, newest);

    let first = get(&owner, "/api/history", StatusCode::OK).await;
    let items = first["items"].as_array().unwrap();
    assert_eq!(items.len(), 20);
    assert_eq!(first["has_more"], true);
    for (item, id) in items.iter().zip(&ids) {
        assert_eq!(
            item,
            &json!({"id": id, "kind": "search", "question": "query",
            "abstained": false, "created_at": if id == &ids[0] { "2026-12-26T12:00:00Z" } else { "2026-12-25T12:00:00Z" }})
        );
    }
    let second = get(&owner, "/api/history?page=2&page_size=20", StatusCode::OK).await;
    assert_eq!(second["items"].as_array().unwrap().len(), 1);
    assert_eq!(second["items"][0]["id"], ids[20]);
    assert_eq!(second["has_more"], false);
    let beyond = get(&owner, "/api/history?page=3", StatusCode::OK).await;
    assert_eq!(beyond, json!({"items": [], "has_more": false}));
    let max_size = get(&owner, "/api/history?page_size=100", StatusCode::OK).await;
    assert_eq!(max_size["items"].as_array().unwrap().len(), 21);
    assert_eq!(max_size["has_more"], false);

    for query in [
        "page=0",
        "page_size=0",
        "page_size=101",
        "page=invalid",
        "page=-1",
    ] {
        let bad = get(
            &owner,
            &format!("/api/history?{query}"),
            StatusCode::BAD_REQUEST,
        )
        .await;
        assert_eq!(bad["error"]["code"], "bad_request");
    }
}

#[sqlx::test]
async fn reads_original_search_answer_and_abstention_bodies_after_source_deletion(pool: MySqlPool) {
    let root = TempDir::new().unwrap();
    let python = MockServer::start().await;
    let api = app(common::state(pool.clone(), root.path(), &python.uri()));
    let owner = common::signed_in(api.clone(), &pool, Role::User).await;
    let admin = common::signed_in(api, &pool, Role::Admin).await;
    let document = Uuid::new_v4();
    sqlx::query("INSERT INTO documents (id, title, source, pmid) VALUES (?, 'Sleep study', 'pubmed', '123')")
        .bind(document)
        .execute(&pool).await.unwrap();
    let chunk = json!({"document_id": document, "chunk_index": 7, "text": "Sleep duration was recorded daily.",
        "section": "Methods", "page": 2, "score": 0.85});
    Mock::given(method("POST"))
        .and(path("/search"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({"chunks": [&chunk]})))
        .expect(1)
        .mount(&python)
        .await;
    let answer = Mock::given(method("POST"))
        .and(path("/answer"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "abstained": false, "answer": "The study measured sleep duration [1].",
            "key_findings": [{"text": "Sleep duration was recorded daily.", "citations": [1]}],
            "citations": [{"marker": 1, "document_id": document, "chunk_index": 7}],
            "chunks": [&chunk]
        })))
        .expect(1)
        .mount_as_scoped(&python)
        .await;
    let search = request(
        &owner,
        Method::POST,
        "/api/search",
        Some(json!({"query": "sleep", "top_k": 8})),
        StatusCode::OK,
    )
    .await;
    let answered = request(
        &owner,
        Method::POST,
        "/api/answer",
        Some(json!({"question": "What was measured?"})),
        StatusCode::OK,
    )
    .await;
    drop(answer);
    Mock::given(method("POST"))
        .and(path("/answer"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "abstained": true, "reason": "insufficient_evidence", "answer": null,
            "key_findings": [], "citations": [], "chunks": [&chunk]
        })))
        .expect(1)
        .mount(&python)
        .await;
    let abstention = request(
        &owner,
        Method::POST,
        "/api/answer",
        Some(json!({"question": "What was not measured?"})),
        StatusCode::OK,
    )
    .await;
    assert_eq!(search["results"][0]["text"], chunk["text"]);
    assert_eq!(answered["citations"][0]["title"], "Sleep study");
    assert_eq!(answered["citations"][0]["pmid"], "123");
    assert_eq!(abstention["reason"], "insufficient_evidence");

    let history = get(&owner, "/api/history", StatusCode::OK).await;
    let items = history["items"].as_array().unwrap();
    assert_eq!(items.len(), 3);
    assert_eq!(
        get(&admin, "/api/history", StatusCode::OK).await["items"],
        json!([])
    );

    Mock::given(method("DELETE"))
        .and(path(format!("/documents/{document}")))
        .respond_with(ResponseTemplate::new(204))
        .expect(1)
        .mount(&python)
        .await;
    request(
        &admin,
        Method::DELETE,
        &format!("/api/admin/documents/{document}"),
        None,
        StatusCode::NO_CONTENT,
    )
    .await;
    assert!(
        backend::db::documents::find_by_pmid(&pool, "123")
            .await
            .unwrap()
            .is_none()
    );
    let calls = python.received_requests().await.unwrap().len();
    for (item, (kind, question, abstained, body)) in items.iter().zip([
        ("answer", "What was not measured?", true, abstention),
        ("answer", "What was measured?", false, answered),
        ("search", "sleep", false, search),
    ]) {
        let id = item["id"].as_str().unwrap();
        let detail = get(&owner, &format!("/api/history/{id}"), StatusCode::OK).await;
        let timestamp = detail["created_at"].as_str().unwrap();
        assert!(timestamp.ends_with('Z'));
        assert!(chrono::DateTime::parse_from_rfc3339(timestamp).is_ok());
        assert_eq!(
            detail,
            json!({"id": id, "kind": kind, "question": question,
            "abstained": abstained, "created_at": timestamp, "response": body})
        );
    }
    assert_eq!(python.received_requests().await.unwrap().len(), calls);

    let history_id = items[1]["id"].as_str().unwrap();
    let detail = format!("/api/history/{history_id}");
    request(
        &owner,
        Method::DELETE,
        &detail,
        None,
        StatusCode::NO_CONTENT,
    )
    .await;
    get(&owner, &detail, StatusCode::NOT_FOUND).await;
    let audit = audit::list(&pool, 1, 20).await.unwrap();
    let [
        history_deleted,
        document_deleted,
        weak_question,
        cited_question,
    ] = audit.items.as_slice()
    else {
        panic!("expected four audit events");
    };
    let user_id = owner_id(&pool, Role::User).await;
    let admin_id = owner_id(&pool, Role::Admin).await;
    assert_eq!(history_deleted.action, "history_deleted");
    assert_eq!(history_deleted.actor_user_id, Some(user_id));
    assert_eq!(
        history_deleted.target_type.as_deref(),
        Some("search_history")
    );
    assert_eq!(history_deleted.target_id.as_deref(), Some(history_id));
    assert_eq!(history_deleted.details, json!({}));
    assert_eq!(document_deleted.action, "document_deleted");
    assert_eq!(document_deleted.actor_user_id, Some(admin_id));
    assert_eq!(document_deleted.target_type.as_deref(), Some("document"));
    assert_eq!(
        document_deleted.target_id.as_deref(),
        Some(document.to_string().as_str())
    );
    assert_eq!(document_deleted.details, json!({}));
    for (event, ids) in [
        (weak_question, json!([])),
        (cited_question, json!([document])),
    ] {
        assert_eq!(event.action, "question_asked");
        assert_eq!(event.actor_user_id, Some(user_id));
        assert_eq!(event.details, json!({"document_ids": ids}));
    }
}

#[sqlx::test]
async fn persistence_failure_returns_no_results_and_rolls_back_answer_and_history_deletion(
    pool: MySqlPool,
) {
    let root = TempDir::new().unwrap();
    let python = MockServer::start().await;
    let api = app(common::state(pool.clone(), root.path(), &python.uri()));
    let owner = common::signed_in(api, &pool, Role::User).await;
    let id = append(
        &pool,
        owner_id(&pool, Role::User).await,
        HistoryKind::Search,
        "saved",
        false,
        &json!({"results": []}),
    )
    .await
    .unwrap();
    let detail = format!("/api/history/{id}");
    Mock::given(method("POST"))
        .and(path("/answer"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "abstained": true, "reason": "insufficient_evidence", "answer": null,
            "key_findings": [], "citations": [], "chunks": []
        })))
        .expect(1)
        .mount(&python)
        .await;
    Mock::given(method("POST"))
        .and(path("/search"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({"chunks": []})))
        .expect(1)
        .mount(&python)
        .await;
    sqlx::query("RENAME TABLE audit_log TO unavailable_audit_log")
        .execute(&pool)
        .await
        .unwrap();
    let internal =
        json!({"error":{"code":"internal_error","message":"An internal error occurred."}});
    assert_eq!(
        request(
            &owner,
            Method::POST,
            "/api/answer",
            Some(json!({"question":"private"})),
            StatusCode::INTERNAL_SERVER_ERROR
        )
        .await,
        internal
    );
    assert_eq!(
        request(
            &owner,
            Method::DELETE,
            &detail,
            None,
            StatusCode::INTERNAL_SERVER_ERROR
        )
        .await,
        internal
    );
    let listing = get(&owner, "/api/history", StatusCode::OK).await;
    assert_eq!(listing["items"].as_array().unwrap().len(), 1);
    assert_eq!(listing["items"][0]["id"], id);
    sqlx::query("RENAME TABLE search_history TO unavailable_history")
        .execute(&pool)
        .await
        .unwrap();
    assert_eq!(
        request(
            &owner,
            Method::POST,
            "/api/search",
            Some(json!({"query":"private","top_k":8})),
            StatusCode::INTERNAL_SERVER_ERROR
        )
        .await,
        internal
    );
}
