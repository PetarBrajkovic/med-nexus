use std::{net::TcpListener, time::Duration};

use backend::{
    db,
    identity::{Credentials, IdentityError, Role, authenticate, find_user, register, seed_admin},
};
use sqlx::{ConnectOptions, MySqlPool};
use tokio::{process::Command, time::timeout};
use uuid::Uuid;

const PASSWORD: &str = "  an example phrase  ";

fn credentials(email: &str, password: &str) -> Credentials {
    Credentials {
        email: email.into(),
        password: password.into(),
    }
}

#[sqlx::test]
async fn registers_with_salted_argon2id_and_authenticates_only_the_exact_password(pool: MySqlPool) {
    let user = register(&pool, credentials("  ReAdEr@Example.ORG ", PASSWORD))
        .await
        .unwrap();
    assert_eq!(user.email, "reader@example.org");
    assert_eq!(user.role, Role::User);
    register(&pool, credentials("other@example.org", PASSWORD))
        .await
        .unwrap();
    let hashes: Vec<String> = sqlx::query_scalar("SELECT password_hash FROM users ORDER BY id")
        .fetch_all(&pool)
        .await
        .unwrap();
    assert_eq!(hashes.len(), 2);
    assert!(
        hashes
            .iter()
            .all(|hash| hash.starts_with("$argon2id$v=19$") && !hash.contains(PASSWORD))
    );
    assert!(hashes[0] != hashes[1]);

    assert_eq!(
        authenticate(&pool, credentials(" READER@example.org ", PASSWORD))
            .await
            .unwrap(),
        user
    );
    assert_eq!(find_user(&pool, user.id).await.unwrap(), Some(user));
    for invalid in [
        credentials("reader@example.org", PASSWORD.trim()),
        credentials("reader@example.org", "other example phrase"),
        credentials("missing@example.org", PASSWORD),
        credentials("reader@example.org", "short"),
        credentials("bad email", PASSWORD),
    ] {
        let error = authenticate(&pool, invalid).await.unwrap_err();
        assert!(matches!(error, IdentityError::InvalidCredentials));
        assert_eq!(error.to_string(), "Wrong email or password");
    }
}

#[sqlx::test]
async fn registration_enforces_unicode_password_length_and_rejects_role_injection(pool: MySqlPool) {
    for invalid in ["", &"é".repeat(11), &"é".repeat(129)] {
        assert!(matches!(
            register(&pool, credentials("reader@example.org", invalid)).await,
            Err(IdentityError::InvalidPassword)
        ));
    }
    for invalid in ["", "reader example.org", "@example.org", "reader@", "a@@b"] {
        assert!(matches!(
            register(&pool, credentials(invalid, PASSWORD)).await,
            Err(IdentityError::InvalidEmail)
        ));
    }
    let injected = serde_json::from_str::<Credentials>(
        r#"{"email":"reader@example.org","password":"example phrase","role":"admin"}"#,
    );
    assert!(injected.is_err());
    let count: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM users")
        .fetch_one(&pool)
        .await
        .unwrap();
    assert_eq!(count, 0);
    for (email, length) in [("reader@example.org", 12), ("other@example.org", 128)] {
        let password = "é".repeat(length);
        let user = register(&pool, credentials(email, &password))
            .await
            .unwrap();
        assert_eq!(user.role, Role::User);
        assert_eq!(
            authenticate(&pool, credentials(email, &password))
                .await
                .unwrap(),
            user
        );
    }
}

#[sqlx::test]
async fn duplicate_email_is_rejected_by_registration_and_mysql(pool: MySqlPool) {
    let original = register(&pool, credentials("reader@example.org", PASSWORD))
        .await
        .unwrap();
    assert!(matches!(
        register(
            &pool,
            credentials("  Reader@EXAMPLE.org  ", "another example phrase")
        )
        .await,
        Err(IdentityError::DuplicateEmail)
    ));
    let duplicate = sqlx::query(
        "INSERT INTO users (email, password_hash)
         SELECT 'READER@example.org', password_hash FROM users WHERE id = ?",
    )
    .bind(original.id)
    .execute(&pool)
    .await
    .unwrap_err();
    assert!(
        duplicate
            .as_database_error()
            .is_some_and(|err| err.is_unique_violation())
    );
    assert_eq!(
        authenticate(&pool, credentials("reader@example.org", PASSWORD))
            .await
            .unwrap(),
        original
    );
}

#[sqlx::test]
async fn losing_seed_attempts_never_promote_or_change_an_existing_user(pool: MySqlPool) {
    seed_admin(&pool, None).await.unwrap();
    let user = register(&pool, credentials("reader@example.org", PASSWORD))
        .await
        .unwrap();
    assert!(matches!(
        seed_admin(&pool, Some(credentials("seed@example.org", "short"))).await,
        Err(IdentityError::InvalidPassword)
    ));
    assert!(matches!(
        seed_admin(
            &pool,
            Some(credentials(
                " READER@example.org ",
                "another example phrase"
            ))
        )
        .await,
        Err(IdentityError::SeedEmailInUse)
    ));
    assert_eq!(
        authenticate(&pool, credentials("reader@example.org", PASSWORD))
            .await
            .unwrap(),
        user
    );

    let (first, second) = tokio::join!(
        seed_admin(&pool, Some(credentials("first@example.org", PASSWORD))),
        seed_admin(&pool, Some(credentials("second@example.org", PASSWORD))),
    );
    first.unwrap();
    second.unwrap();
    let count: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM users WHERE role = 'admin'")
        .fetch_one(&pool)
        .await
        .unwrap();
    assert_eq!(count, 1);
}

#[sqlx::test]
async fn seed_does_not_add_a_second_admin_if_one_already_exists(pool: MySqlPool) {
    let user = register(&pool, credentials("reader@example.org", PASSWORD))
        .await
        .unwrap();
    sqlx::query("UPDATE users SET role = 'admin' WHERE id = ?")
        .bind(user.id)
        .execute(&pool)
        .await
        .unwrap();
    seed_admin(&pool, Some(credentials("seed@example.org", PASSWORD)))
        .await
        .unwrap();
    let count: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM users")
        .fetch_one(&pool)
        .await
        .unwrap();
    assert_eq!(count, 1);
    assert_eq!(
        find_user(&pool, user.id).await.unwrap().unwrap().role,
        Role::Admin
    );
}

#[sqlx::test(migrations = false)]
async fn startup_seed_is_durable_across_process_restarts(pool: MySqlPool) {
    const EMAIL: &str = "读者@example.org";
    const LITERAL_PASSWORD: &str = "  example $WORD phrase  ";
    const CHANGED_PASSWORD: &str = "a replacement phrase";
    let dotenv = format!(
        "WORD=expanded\nADMIN_SEED_EMAIL={EMAIL}\nADMIN_SEED_PASSWORD='{LITERAL_PASSWORD}'\n"
    );
    start_until_bind(&pool, EMAIL, LITERAL_PASSWORD, Some(&dotenv)).await;
    let seeded = authenticate(&pool, credentials(EMAIL, LITERAL_PASSWORD))
        .await
        .unwrap();
    assert_eq!(seeded.email, EMAIL);
    assert_eq!(seeded.role, Role::Admin);
    for wrong in [LITERAL_PASSWORD.trim(), "  example expanded phrase  "] {
        assert!(matches!(
            authenticate(&pool, credentials(EMAIL, wrong)).await,
            Err(IdentityError::InvalidCredentials)
        ));
    }

    start_until_bind(&pool, EMAIL, CHANGED_PASSWORD, None).await;
    assert_eq!(
        authenticate(&pool, credentials(EMAIL, LITERAL_PASSWORD))
            .await
            .unwrap(),
        seeded
    );
    assert!(matches!(
        authenticate(&pool, credentials(EMAIL, CHANGED_PASSWORD)).await,
        Err(IdentityError::InvalidCredentials)
    ));

    sqlx::query("UPDATE users SET role = 'user' WHERE id = ?")
        .bind(seeded.id)
        .execute(&pool)
        .await
        .unwrap();
    start_until_bind(&pool, "other@example.org", CHANGED_PASSWORD, None).await;
    let users: Vec<(u64, Role)> = sqlx::query_as("SELECT id, role FROM users")
        .fetch_all(&pool)
        .await
        .unwrap();
    assert_eq!(users, [(seeded.id, Role::User)]);
}

async fn start_until_bind(pool: &MySqlPool, email: &str, password: &str, dotenv: Option<&str>) {
    let url = pool.connect_options().to_url_lossy();
    assert!(url.path().starts_with("/_sqlx_test_"));
    let port = TcpListener::bind("127.0.0.1:0").unwrap();
    let cwd = tempfile::tempdir().unwrap();
    std::fs::write(cwd.path().join(".env"), dotenv.unwrap_or_default()).unwrap();
    let mut command = Command::new(env!("CARGO_BIN_EXE_backend"));
    command
        .kill_on_drop(true)
        .current_dir(cwd.path())
        .env("DATABASE_URL", url.as_str())
        .env("PYTHON_URL", "http://127.0.0.1:8000")
        .env("BIND_ADDR", port.local_addr().unwrap().to_string())
        .env_remove("WORD")
        .env_remove("ADMIN_SEED_EMAIL")
        .env_remove("ADMIN_SEED_PASSWORD")
        .env("RUST_LOG", "info,sqlx=debug");
    if dotenv.is_none() {
        command
            .env("ADMIN_SEED_EMAIL", email)
            .env("ADMIN_SEED_PASSWORD", password);
    }
    let output = timeout(Duration::from_secs(15), command.output())
        .await
        .expect("backend did not exit after the expected bind failure")
        .expect("could not launch backend");
    assert!(!output.status.success());
    assert!(String::from_utf8_lossy(&output.stderr).contains("could not bind API listener"));
    for stream in [&output.stdout, &output.stderr] {
        let logs = String::from_utf8_lossy(stream);
        assert!(
            !logs.contains(email) && !logs.contains(password.trim()) && !logs.contains("$argon2")
        );
    }
}

#[sqlx::test(migrations = false)]
async fn upgrades_s3_pdf_data_and_adds_nullable_attribution_foreign_keys(pool: MySqlPool) {
    sqlx::migrate!().run_to(2, &pool).await.unwrap();
    let job = sqlx::query(
        "INSERT INTO ingest_jobs (kind, params, status, total, indexed)
         VALUES ('pdf', '{}', 'completed', 1, 1)",
    )
    .execute(&pool)
    .await
    .unwrap()
    .last_insert_id();
    let document = Uuid::new_v4();
    sqlx::query(
        "INSERT INTO documents (id, source, title, status, ingest_job_id, file_path, page_count)
         VALUES (?, 'pdf', 'S3 PDF', 'indexed', ?, 'data/uploads/example.pdf', 1)",
    )
    .bind(document)
    .bind(job)
    .execute(&pool)
    .await
    .unwrap();
    let summary = db::pdf::PdfSummary {
        document_id: document,
        document_summary: "S3 document summary".into(),
        section_summaries: vec![db::pdf::SectionSummary {
            title: "Page 1".into(),
            summary: "S3 page summary".into(),
        }],
    };
    db::pdf::save_summary(&pool, &summary).await.unwrap();

    db::migrate(&pool).await.unwrap();
    let old_job: (String, u32, Option<u64>) = sqlx::query_as(
        "SELECT CAST(status AS CHAR), indexed, started_by FROM ingest_jobs WHERE id = ?",
    )
    .bind(job)
    .fetch_one(&pool)
    .await
    .unwrap();
    assert_eq!(old_job, ("completed".into(), 1, None));
    let old_doc: (String, String, Option<u64>, Option<u64>) = sqlx::query_as(
        "SELECT title, CAST(status AS CHAR), ingest_job_id, uploaded_by FROM documents WHERE id = ?",
    )
    .bind(document)
    .fetch_one(&pool)
    .await
    .unwrap();
    assert_eq!(
        old_doc,
        ("S3 PDF".into(), "indexed".into(), Some(job), None)
    );
    assert_eq!(
        db::pdf::find_summary(&pool, document).await.unwrap(),
        Some(summary)
    );

    let actor = register(&pool, credentials("reader@example.org", PASSWORD))
        .await
        .unwrap();
    let update_job = "UPDATE ingest_jobs SET started_by = ? WHERE id = ?";
    let update_document = "UPDATE documents SET uploaded_by = ? WHERE id = ?";
    for (result, missing) in [
        (
            sqlx::query(update_job)
                .bind(actor.id)
                .bind(job)
                .execute(&pool)
                .await,
            sqlx::query(update_job)
                .bind(actor.id + 1)
                .bind(job)
                .execute(&pool)
                .await,
        ),
        (
            sqlx::query(update_document)
                .bind(actor.id)
                .bind(document)
                .execute(&pool)
                .await,
            sqlx::query(update_document)
                .bind(actor.id + 1)
                .bind(document)
                .execute(&pool)
                .await,
        ),
    ] {
        assert_eq!(result.unwrap().rows_affected(), 1);
        assert!(
            missing
                .unwrap_err()
                .as_database_error()
                .is_some_and(|err| err.is_foreign_key_violation())
        );
    }
}
