use argon2::{
    Argon2, PasswordHash, PasswordHasher, PasswordVerifier,
    password_hash::{Error as PasswordError, SaltString},
};
use serde::{Deserialize, Serialize};
use sqlx::{MySql, MySqlConnection, MySqlPool, Type, mysql::MySqlTypeInfo};

use crate::audit::{self, Event};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Credentials {
    pub email: String,
    pub password: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, sqlx::Encode, sqlx::Decode)]
#[serde(rename_all = "lowercase")]
#[sqlx(rename_all = "lowercase")]
pub enum Role {
    User,
    Admin,
}

impl Type<MySql> for Role {
    fn type_info() -> MySqlTypeInfo {
        <str as Type<MySql>>::type_info()
    }

    fn compatible(ty: &MySqlTypeInfo) -> bool {
        <str as Type<MySql>>::compatible(ty)
    }
}

#[derive(Debug, PartialEq, Eq, sqlx::FromRow)]
pub struct User {
    pub id: u64,
    pub email: String,
    pub role: Role,
}

#[derive(Debug, thiserror::Error)]
pub enum IdentityError {
    #[error("Enter a valid email address")]
    InvalidEmail,
    #[error("Password must contain 12–128 characters")]
    InvalidPassword,
    #[error("Email is already registered")]
    DuplicateEmail,
    #[error("Wrong email or password")]
    InvalidCredentials,
    #[error("Admin seed email is already registered; no user was promoted")]
    SeedEmailInUse,
    #[error("Identity database operation failed")]
    Database,
    #[error("Password hashing operation failed")]
    Hashing,
}

impl From<sqlx::Error> for IdentityError {
    fn from(_: sqlx::Error) -> Self {
        Self::Database
    }
}

pub async fn register(pool: &MySqlPool, credentials: Credentials) -> Result<User, IdentityError> {
    let (email, password) = validate(credentials)?;
    let hash = hash_password(password).await?;
    let mut tx = pool.begin().await?;
    let id = insert_user(&mut tx, &email, &hash, Role::User).await?;
    audit::append(&mut *tx, Event::Registered { actor: id })
        .await
        .map_err(|_| IdentityError::Database)?;
    tx.commit().await?;
    Ok(User {
        id,
        email,
        role: Role::User,
    })
}

pub async fn authenticate(
    pool: &MySqlPool,
    credentials: Credentials,
) -> Result<User, IdentityError> {
    let (email, password) = validate(credentials).map_err(|_| IdentityError::InvalidCredentials)?;
    let Some((id, email, role, hash)) = sqlx::query_as::<_, (u64, String, Role, String)>(
        "SELECT id, email, role, password_hash FROM users WHERE email = ?",
    )
    .bind(email)
    .fetch_optional(pool)
    .await?
    else {
        return Err(IdentityError::InvalidCredentials);
    };
    tokio::task::spawn_blocking(move || {
        let hash = PasswordHash::new(&hash).map_err(|_| IdentityError::Hashing)?;
        match Argon2::default().verify_password(password.as_bytes(), &hash) {
            Ok(()) => Ok(()),
            Err(PasswordError::Password) => Err(IdentityError::InvalidCredentials),
            Err(_) => Err(IdentityError::Hashing),
        }
    })
    .await
    .map_err(|_| IdentityError::Hashing)??;
    Ok(User { id, email, role })
}

pub async fn find_user(pool: &MySqlPool, id: u64) -> Result<Option<User>, IdentityError> {
    Ok(
        sqlx::query_as("SELECT id, email, role FROM users WHERE id = ?")
            .bind(id)
            .fetch_optional(pool)
            .await?,
    )
}

pub(crate) async fn list_users(pool: &MySqlPool) -> Result<Vec<User>, IdentityError> {
    Ok(
        sqlx::query_as("SELECT id, email, role FROM users ORDER BY id")
            .fetch_all(pool)
            .await?,
    )
}

pub(crate) async fn promote(pool: &MySqlPool, actor: u64, id: u64) -> Result<bool, IdentityError> {
    let mut tx = pool.begin().await?;
    let updated = sqlx::query("UPDATE users SET role = 'admin' WHERE id = ? AND role = 'user'")
        .bind(id)
        .execute(&mut *tx)
        .await?;
    let exists = if updated.rows_affected() != 0 {
        audit::append(&mut *tx, Event::UserPromoted { actor, user_id: id })
            .await
            .map_err(|_| IdentityError::Database)?;
        true
    } else {
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM users WHERE id = ?)")
            .bind(id)
            .fetch_one(&mut *tx)
            .await?
    };
    tx.commit().await?;
    Ok(exists)
}

pub async fn seed_admin(
    pool: &MySqlPool,
    credentials: Option<Credentials>,
) -> Result<(), IdentityError> {
    let Some(credentials) = credentials else {
        return Ok(());
    };
    let mut tx = pool.begin().await?;
    let completed: bool =
        sqlx::query_scalar("SELECT completed FROM admin_seed WHERE id = 1 FOR UPDATE")
            .fetch_one(&mut *tx)
            .await?;
    if completed {
        tx.commit().await?;
        return Ok(());
    }

    let admin_exists: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM users WHERE role = 'admin')")
            .fetch_one(&mut *tx)
            .await?;
    if !admin_exists {
        let (email, password) = validate(credentials)?;
        let hash = hash_password(password).await?;
        match insert_user(&mut tx, &email, &hash, Role::Admin).await {
            Err(IdentityError::DuplicateEmail) => return Err(IdentityError::SeedEmailInUse),
            result => {
                result?;
            }
        }
    }
    sqlx::query("UPDATE admin_seed SET completed = TRUE WHERE id = 1")
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(())
}

fn validate(credentials: Credentials) -> Result<(String, String), IdentityError> {
    let email = credentials.email.trim().to_lowercase();
    if email.chars().count() > 254
        || email.chars().any(|c| c.is_whitespace() || c.is_control())
        || !email.split_once('@').is_some_and(|(local, domain)| {
            !local.is_empty() && !domain.is_empty() && !domain.contains('@')
        })
    {
        return Err(IdentityError::InvalidEmail);
    }
    if !(12..=128).contains(&credentials.password.chars().count()) {
        return Err(IdentityError::InvalidPassword);
    }
    Ok((email, credentials.password))
}

async fn hash_password(password: String) -> Result<String, IdentityError> {
    tokio::task::spawn_blocking(move || {
        let salt = SaltString::encode_b64(&rand::random::<[u8; 16]>())
            .map_err(|_| IdentityError::Hashing)?;
        Argon2::default()
            .hash_password(password.as_bytes(), &salt)
            .map(|hash| hash.to_string())
            .map_err(|_| IdentityError::Hashing)
    })
    .await
    .map_err(|_| IdentityError::Hashing)?
}

async fn insert_user(
    conn: &mut MySqlConnection,
    email: &str,
    hash: &str,
    role: Role,
) -> Result<u64, IdentityError> {
    let result = sqlx::query("INSERT INTO users (email, password_hash, role) VALUES (?, ?, ?)")
        .bind(email)
        .bind(hash)
        .bind(role)
        .execute(conn)
        .await
        .map_err(|error| {
            if error
                .as_database_error()
                .is_some_and(|e| e.is_unique_violation())
            {
                IdentityError::DuplicateEmail
            } else {
                IdentityError::Database
            }
        })?;
    Ok(result.last_insert_id())
}
