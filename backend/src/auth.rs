use std::sync::{Arc, OnceLock};

use axum::{
    Json,
    extract::{FromRequestParts, Request, State, rejection::JsonRejection},
    http::{HeaderValue, Method, StatusCode, header, request::Parts},
    middleware::Next,
    response::{IntoResponse, Response},
};
use serde::{Deserialize, Serialize};
use time::{Duration, OffsetDateTime};
use tower_sessions::{
    Expiry, Session, SessionManagerLayer,
    cookie::{Cookie, SameSite},
    session::Id,
};

use crate::{
    AppState,
    audit::{self, Event},
    db::sessions::MysqlSessions,
    error::AppError,
    identity::{self, Credentials, IdentityError, Role, User},
};

const USER_ID: &str = "user_id";
const SESSION_NAME: &str = "mednexus_session";
const SESSION_PATH: &str = "/api";
const SESSION_SAME_SITE: SameSite = SameSite::Lax;
const SESSION_IDLE: Duration = Duration::hours(8);

#[derive(Clone, Default)]
struct ValidatedSession(Arc<OnceLock<Id>>);

fn secure_cookie(state: &AppState) -> bool {
    state
        .config
        .trusted_origins
        .iter()
        .all(|origin| origin.starts_with("https://"))
}

pub(crate) fn session_layer(state: &AppState) -> SessionManagerLayer<MysqlSessions> {
    SessionManagerLayer::new(MysqlSessions(state.pool.clone()))
        .with_name(SESSION_NAME)
        .with_path(SESSION_PATH)
        .with_http_only(true)
        .with_same_site(SESSION_SAME_SITE)
        .with_secure(secure_cookie(state))
        .with_expiry(Expiry::OnInactivity(SESSION_IDLE))
        .with_always_save(true)
}

pub(crate) struct SignedIn(pub User);

impl FromRequestParts<AppState> for SignedIn {
    type Rejection = AppError;

    async fn from_request_parts(
        parts: &mut Parts,
        state: &AppState,
    ) -> Result<Self, Self::Rejection> {
        let session = Session::from_request_parts(parts, state)
            .await
            .map_err(|_| AppError::Internal)?;
        let id = session.get(USER_ID).await?.ok_or(AppError::Unauthorized)?;
        let user = identity::find_user(&state.pool, id)
            .await?
            .ok_or(AppError::Unauthorized)?;
        if let Some(validated) = parts.extensions.get::<ValidatedSession>()
            && let Some(id) = session.id()
        {
            let _ = validated.0.set(id);
        }
        Ok(Self(user))
    }
}

pub(crate) struct Admin(pub User);

impl FromRequestParts<AppState> for Admin {
    type Rejection = AppError;

    async fn from_request_parts(
        parts: &mut Parts,
        state: &AppState,
    ) -> Result<Self, Self::Rejection> {
        let SignedIn(user) = SignedIn::from_request_parts(parts, state).await?;
        require_admin(&user)?;
        Ok(Self(user))
    }
}

pub(crate) fn require_admin(user: &User) -> Result<(), AppError> {
    if user.role == Role::Admin {
        Ok(())
    } else {
        Err(AppError::Forbidden)
    }
}

#[derive(Serialize)]
pub(crate) struct Profile {
    email: String,
    role: Role,
}

impl From<User> for Profile {
    fn from(user: User) -> Self {
        Self {
            email: user.email,
            role: user.role,
        }
    }
}

#[derive(Deserialize)]
#[serde(untagged, deny_unknown_fields)]
pub(crate) enum CredentialsBody {
    Object { email: String, password: String },
}

fn credentials(
    body: Result<Json<CredentialsBody>, JsonRejection>,
) -> Result<Credentials, AppError> {
    let Json(CredentialsBody::Object { email, password }) =
        body.map_err(|error| AppError::BadRequest(error.to_string()))?;
    Ok(Credentials { email, password })
}

pub(crate) async fn register(
    State(state): State<AppState>,
    body: Result<Json<CredentialsBody>, JsonRejection>,
) -> Result<StatusCode, AppError> {
    identity::register(&state.pool, credentials(body)?).await?;
    Ok(StatusCode::CREATED)
}

pub(crate) async fn login(
    State(state): State<AppState>,
    session: Session,
    body: Result<Json<CredentialsBody>, JsonRejection>,
) -> Result<Json<Profile>, AppError> {
    let credentials = credentials(body)?;
    let email = credentials.email.clone();
    let user = match identity::authenticate(&state.pool, credentials).await {
        Ok(user) => user,
        Err(IdentityError::InvalidCredentials) => {
            audit_auth_outcome(&state, Event::LoginFailed { email: &email }).await;
            return Err(IdentityError::InvalidCredentials.into());
        }
        Err(error) => return Err(error.into()),
    };
    audit::append(&state.pool, Event::LoggedIn { actor: user.id }).await?;
    session.cycle_id().await?;
    session.insert(USER_ID, user.id).await?;
    Ok(Json(user.into()))
}

pub(crate) async fn logout(
    SignedIn(user): SignedIn,
    State(state): State<AppState>,
    session: Session,
) -> Result<StatusCode, AppError> {
    session.flush().await?;
    audit_auth_outcome(&state, Event::LoggedOut { actor: user.id }).await;
    Ok(StatusCode::NO_CONTENT)
}

async fn audit_auth_outcome(state: &AppState, event: Event<'_>) {
    if let Err(error) = audit::append(&state.pool, event).await {
        tracing::error!(%error, "could not record authentication outcome");
    }
}

pub(crate) async fn me(SignedIn(user): SignedIn) -> Json<Profile> {
    Json(user.into())
}

pub(crate) async fn browser_api(
    State(state): State<AppState>,
    mut request: Request,
    next: Next,
) -> Result<Response, AppError> {
    if matches!(
        *request.method(),
        Method::POST | Method::PUT | Method::PATCH | Method::DELETE
    ) {
        let mut origins = request.headers().get_all(header::ORIGIN).iter();
        let trusted = origins.next().is_some_and(|origin| {
            state
                .config
                .trusted_origins
                .iter()
                .any(|trusted| origin == trusted.as_str())
        });
        if !trusted || origins.next().is_some() {
            return Err(AppError::UntrustedOrigin);
        }
    }
    let validated = ValidatedSession::default();
    request.extensions_mut().insert(validated.clone());
    let mut response = next.run(request).await;
    if response.status() == StatusCode::INTERNAL_SERVER_ERROR
        && !response.headers().contains_key(header::CONTENT_TYPE)
    {
        response = AppError::Internal.into_response();
    }
    if response.status().is_server_error()
        && let Some(&id) = validated.0.get()
    {
        refresh_after_server_error(&state, id, &mut response).await;
    }
    response
        .headers_mut()
        .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    Ok(response)
}

async fn refresh_after_server_error(state: &AppState, id: Id, response: &mut Response) {
    let store = MysqlSessions(state.pool.clone());
    let deadline = OffsetDateTime::now_utc() + SESSION_IDLE;
    match store.refresh_expiry(id, deadline).await {
        Ok(true) => {
            let cookie = Cookie::build((SESSION_NAME, id.to_string()))
                .path(SESSION_PATH)
                .http_only(true)
                .same_site(SESSION_SAME_SITE)
                .secure(secure_cookie(state))
                .max_age(SESSION_IDLE)
                .build();
            response.headers_mut().append(
                header::SET_COOKIE,
                HeaderValue::from_str(&cookie.to_string()).expect("valid session cookie"),
            );
        }
        Ok(false) => {}
        Err(error) => tracing::warn!(%error, "session expiry refresh failed"),
    }
}
