#[path = "../src/audit.rs"]
mod audit;

use audit::{AuditError, Event, append, list};
use serde_json::json;
use sqlx::MySqlPool;
use uuid::Uuid;

#[sqlx::test]
async fn stores_only_event_metadata(pool: MySqlPool) {
    let actor = 42;
    let document_id = Uuid::new_v4();
    let cited = [document_id];
    let cases = [
        (Event::Registered { actor }, "registered", None, json!({})),
        (Event::LoggedIn { actor }, "logged_in", None, json!({})),
        (Event::LoggedOut { actor }, "logged_out", None, json!({})),
        (
            Event::PubmedImported { actor, job_id: 5 },
            "pubmed_imported",
            Some(("ingest_job", "5".to_owned())),
            json!({}),
        ),
        (
            Event::PdfUploaded { actor, document_id },
            "pdf_uploaded",
            Some(("document", document_id.to_string())),
            json!({}),
        ),
        (
            Event::QuestionAsked {
                actor,
                document_ids: &cited,
            },
            "question_asked",
            None,
            json!({ "document_ids": [document_id.to_string()] }),
        ),
        (
            Event::QuestionAsked {
                actor,
                document_ids: &[],
            },
            "question_asked",
            None,
            json!({ "document_ids": [] }),
        ),
        (
            Event::UserPromoted { actor, user_id: 9 },
            "user_promoted",
            Some(("user", "9".to_owned())),
            json!({}),
        ),
        (
            Event::DocumentDeleted { actor, document_id },
            "document_deleted",
            Some(("document", document_id.to_string())),
            json!({}),
        ),
        (
            Event::HistoryDeleted {
                actor,
                history_id: 17,
            },
            "history_deleted",
            Some(("search_history", "17".to_owned())),
            json!({}),
        ),
    ];
    let mut expected = Vec::new();
    for (event, action, target, details) in cases {
        append(&pool, event).await.unwrap();
        expected.push((action, target, details));
    }
    let email = "unknown@example.org";
    append(&pool, Event::LoginFailed { email }).await.unwrap();

    let page = list(&pool, 1, 20).await.unwrap();
    assert!(!page.has_more);
    assert_eq!(page.items.len(), expected.len() + 1);
    let (anonymous, signed_in) = page.items.split_first().unwrap();
    assert_eq!(anonymous.actor_user_id, None);
    assert_eq!(anonymous.action, "login_failed");
    assert_eq!(anonymous.target_type, None);
    assert_eq!(anonymous.target_id, None);
    assert_eq!(anonymous.details, json!({ "email": email }));
    for (entry, (action, target, details)) in signed_in.iter().zip(expected.into_iter().rev()) {
        assert_eq!(entry.actor_user_id, Some(actor));
        assert_eq!(entry.action, action);
        assert_eq!(
            entry.target_type.as_deref(),
            target.as_ref().map(|(kind, _)| *kind)
        );
        assert_eq!(
            entry.target_id.as_deref(),
            target.as_ref().map(|(_, id)| id.as_str())
        );
        assert_eq!(entry.details, details);
    }
}

#[sqlx::test]
async fn retains_actor_target_and_cited_ids_after_deletion(pool: MySqlPool) {
    sqlx::query(
        "INSERT INTO users (id, email, password_hash) VALUES
         (1, 'actor@example.org', 'unused'), (2, 'target@example.org', 'unused')",
    )
    .execute(&pool)
    .await
    .unwrap();
    let document_id = Uuid::new_v4();
    sqlx::query("INSERT INTO documents (id, source, title) VALUES (?, 'pdf', 'Private title')")
        .bind(document_id)
        .execute(&pool)
        .await
        .unwrap();
    append(
        &pool,
        Event::UserPromoted {
            actor: 1,
            user_id: 2,
        },
    )
    .await
    .unwrap();
    append(
        &pool,
        Event::PdfUploaded {
            actor: 1,
            document_id,
        },
    )
    .await
    .unwrap();
    append(
        &pool,
        Event::QuestionAsked {
            actor: 1,
            document_ids: &[document_id],
        },
    )
    .await
    .unwrap();

    let documents = sqlx::query("DELETE FROM documents WHERE id = ?")
        .bind(document_id)
        .execute(&pool)
        .await
        .unwrap();
    let users = sqlx::query("DELETE FROM users WHERE id IN (1, 2)")
        .execute(&pool)
        .await
        .unwrap();
    assert_eq!(documents.rows_affected(), 1);
    assert_eq!(users.rows_affected(), 2);

    let page = list(&pool, 1, 20).await.unwrap();
    let [question, upload, promotion] = page.items.as_slice() else {
        panic!("expected three retained events")
    };
    assert!(
        page.items
            .iter()
            .all(|event| event.actor_user_id == Some(1))
    );
    assert_eq!(
        question.details,
        json!({"document_ids": [document_id.to_string()]})
    );
    assert_eq!(
        upload.target_id.as_deref(),
        Some(document_id.to_string().as_str())
    );
    assert_eq!(promotion.target_id.as_deref(), Some("2"));
}

#[sqlx::test]
async fn pages_newest_first_with_stable_ties(pool: MySqlPool) {
    let empty = list(&pool, 1, 100).await.unwrap();
    assert!(empty.items.is_empty());
    assert!(!empty.has_more);
    for (page, size) in [(0, 20), (1, 0), (1, 101)] {
        assert!(matches!(
            list(&pool, page, size).await,
            Err(AuditError::InvalidPaging)
        ));
    }

    let mut conn = pool.acquire().await.unwrap();
    sqlx::query("SET timestamp = 1767225601")
        .execute(&mut *conn)
        .await
        .unwrap();
    append(&mut *conn, Event::LoggedIn { actor: 1 })
        .await
        .unwrap();
    append(&mut *conn, Event::LoggedIn { actor: 2 })
        .await
        .unwrap();
    sqlx::query("SET timestamp = 1767225600")
        .execute(&mut *conn)
        .await
        .unwrap();
    append(&mut *conn, Event::LoggedIn { actor: 3 })
        .await
        .unwrap();
    drop(conn);

    let first = list(&pool, 1, 2).await.unwrap();
    assert!(first.has_more);
    assert_eq!(
        first
            .items
            .iter()
            .map(|entry| entry.actor_user_id)
            .collect::<Vec<_>>(),
        [Some(2), Some(1)]
    );
    assert!(first.items[0].id > first.items[1].id);
    assert_eq!(first.items[0].created_at, first.items[1].created_at);
    assert_eq!(
        first.items[0].created_at.to_rfc3339(),
        "2026-01-01T00:00:01+00:00"
    );
    let last = list(&pool, 2, 2).await.unwrap();
    assert!(!last.has_more);
    assert_eq!(last.items.len(), 1);
    assert_eq!(last.items[0].actor_user_id, Some(3));
    let beyond = list(&pool, 3, 2).await.unwrap();
    assert!(beyond.items.is_empty());
    assert!(!beyond.has_more);
}

#[tokio::test]
async fn database_failure_is_not_an_empty_page_or_successful_append() {
    let pool = MySqlPool::connect_lazy("mysql://localhost/unused").unwrap();
    pool.close().await;
    assert!(matches!(
        list(&pool, 1, 20).await,
        Err(AuditError::Database)
    ));
    assert!(matches!(
        append(&pool, Event::LoggedOut { actor: 1 }).await,
        Err(AuditError::Database)
    ));
}
