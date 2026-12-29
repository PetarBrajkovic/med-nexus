use std::{path::Path, sync::Arc};

use axum::{
    Router,
    extract::Request,
    http::header,
    middleware::{self, Next},
};
use backend::{AppState, config::Config, identity::Role, python::PythonClient};
use sqlx::MySqlPool;
use tower_sessions::session::Id;

pub const ORIGIN: &str = "http://localhost:5173";

pub fn state(pool: MySqlPool, static_dir: &Path, python_url: &str) -> AppState {
    AppState {
        pool,
        python: PythonClient::new(python_url).unwrap(),
        config: Arc::new(Config {
            database_url: String::new(),
            python_url: python_url.into(),
            bind_address: "127.0.0.1:0".parse().unwrap(),
            static_dir: static_dir.into(),
            trusted_origins: vec![ORIGIN.into()],
        }),
    }
}

pub async fn signed_in(api: Router, pool: &MySqlPool, role: Role) -> Router {
    let email = match role {
        Role::User => "fixture-user@example.org",
        Role::Admin => "fixture-admin@example.org",
    };
    sqlx::query(
        "INSERT INTO users (email, password_hash, role) VALUES (?, '', ?) AS fixture
                 ON DUPLICATE KEY UPDATE email = fixture.email",
    )
    .bind(email)
    .bind(role)
    .execute(pool)
    .await
    .unwrap();
    let id: u64 = sqlx::query_scalar("SELECT id FROM users WHERE email = ?")
        .bind(email)
        .fetch_one(pool)
        .await
        .unwrap();
    let session = Id::default().to_string();
    sqlx::query(
        "INSERT INTO sessions (id, data, expires_at)
                 VALUES (?, JSON_OBJECT('user_id', ?), UNIX_TIMESTAMP() + 28800)",
    )
    .bind(&session)
    .bind(id)
    .execute(pool)
    .await
    .unwrap();
    let cookie = format!("mednexus_session={session}").parse().unwrap();
    api.layer(middleware::from_fn(
        move |mut request: Request, next: Next| {
            let cookie = header::HeaderValue::clone(&cookie);
            async move {
                let headers = request.headers_mut();
                headers
                    .entry(header::ORIGIN)
                    .or_insert(header::HeaderValue::from_static(ORIGIN));
                headers.entry(header::COOKIE).or_insert(cookie);
                next.run(request).await
            }
        },
    ))
}
