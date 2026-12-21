use backend::db::{
    self,
    documents::{
        DocumentStatus, NewPubmedDocument, Source, find_by_id, find_by_pmid, insert_pending_pubmed,
        mark_failed, mark_indexed,
    },
};
use sqlx::MySqlPool;
use uuid::Uuid;

fn aspirin() -> NewPubmedDocument {
    NewPubmedDocument {
        ingest_job_id: None,
        pmid: "12345678".into(),
        title: "Aspirin and cardiovascular outcomes".into(),
        journal: Some("The Lancet".into()),
        year: Some(2019),
        authors: vec!["Smith J".into(), "Novak A".into()],
        mesh_terms: vec!["Aspirin".into(), "Myocardial Infarction".into()],
    }
}

#[sqlx::test]
async fn migrations_create_both_tables(pool: MySqlPool) {
    let tables: Vec<String> = sqlx::query_scalar(
        "SELECT CAST(table_name AS CHAR) FROM information_schema.tables
         WHERE table_schema = DATABASE() ORDER BY table_name",
    )
    .fetch_all(&pool)
    .await
    .unwrap();

    assert!(tables.contains(&"documents".to_string()), "{tables:?}");
    assert!(tables.contains(&"ingest_jobs".to_string()), "{tables:?}");
}

#[sqlx::test]
async fn running_migrations_again_is_a_no_op(pool: MySqlPool) {
    db::migrate(&pool).await.unwrap();
    db::migrate(&pool).await.unwrap();
}

#[sqlx::test]
async fn inserted_document_is_pending_and_readable_by_id(pool: MySqlPool) {
    let id = insert_pending_pubmed(&pool, &aspirin()).await.unwrap();

    let doc = find_by_id(&pool, id).await.unwrap().unwrap();

    assert_eq!(doc.id, id);
    assert_eq!(doc.source, Source::Pubmed);
    assert_eq!(doc.status, DocumentStatus::Pending);
    assert_eq!(doc.error, None);
    assert_eq!(doc.pmid.as_deref(), Some("12345678"));
    assert_eq!(doc.title, "Aspirin and cardiovascular outcomes");
    assert_eq!(doc.journal.as_deref(), Some("The Lancet"));
    assert_eq!(doc.year, Some(2019));
    assert_eq!(doc.authors, ["Smith J", "Novak A"]);
    assert_eq!(doc.mesh_terms, ["Aspirin", "Myocardial Infarction"]);
}

#[sqlx::test]
async fn inserted_document_is_readable_by_pmid(pool: MySqlPool) {
    let id = insert_pending_pubmed(&pool, &aspirin()).await.unwrap();

    let doc = find_by_pmid(&pool, "12345678").await.unwrap().unwrap();

    assert_eq!(doc.id, id);
}

#[sqlx::test]
async fn missing_documents_are_none(pool: MySqlPool) {
    assert_eq!(find_by_id(&pool, Uuid::new_v4()).await.unwrap(), None);
    assert_eq!(find_by_pmid(&pool, "99999999").await.unwrap(), None);
}

#[sqlx::test]
async fn id_is_stored_as_16_bytes(pool: MySqlPool) {
    let id = insert_pending_pubmed(&pool, &aspirin()).await.unwrap();

    let (len, text): (i64, String) =
        sqlx::query_as("SELECT LENGTH(id), BIN_TO_UUID(id) FROM documents")
            .fetch_one(&pool)
            .await
            .unwrap();

    assert_eq!(len, 16);
    assert_eq!(text, id.to_string());
}

#[sqlx::test]
async fn duplicate_pmid_is_rejected(pool: MySqlPool) {
    insert_pending_pubmed(&pool, &aspirin()).await.unwrap();

    let err = insert_pending_pubmed(&pool, &aspirin()).await.unwrap_err();

    assert!(
        err.as_database_error()
            .is_some_and(|e| e.is_unique_violation()),
        "{err:?}"
    );
}

#[sqlx::test]
async fn mark_indexed_sets_status_and_clears_error(pool: MySqlPool) {
    let id = insert_pending_pubmed(&pool, &aspirin()).await.unwrap();
    mark_failed(&pool, id, "timeout").await.unwrap();

    mark_indexed(&pool, id).await.unwrap();

    let doc = find_by_id(&pool, id).await.unwrap().unwrap();
    assert_eq!(doc.status, DocumentStatus::Indexed);
    assert_eq!(doc.error, None);
}

#[sqlx::test]
async fn mark_failed_records_the_error(pool: MySqlPool) {
    let id = insert_pending_pubmed(&pool, &aspirin()).await.unwrap();

    mark_failed(&pool, id, "empty text").await.unwrap();

    let doc = find_by_id(&pool, id).await.unwrap().unwrap();
    assert_eq!(doc.status, DocumentStatus::Failed);
    assert_eq!(doc.error.as_deref(), Some("empty text"));
}

#[sqlx::test]
async fn status_change_on_unknown_id_is_row_not_found(pool: MySqlPool) {
    let unknown = Uuid::new_v4();

    let indexed = mark_indexed(&pool, unknown).await;
    let failed = mark_failed(&pool, unknown, "x").await;

    assert!(matches!(indexed, Err(sqlx::Error::RowNotFound)));
    assert!(matches!(failed, Err(sqlx::Error::RowNotFound)));
}
