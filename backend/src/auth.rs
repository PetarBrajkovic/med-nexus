use std::sync::Arc;

use axum::{
    Json,
    extract::{FromRequestParts, Request, State, rejection::JsonRejection},
    http::{HeaderValue, Method, StatusCode, header, request::Parts},
    middleware::Next,
    response::{IntoResponse, Response},
};
use serde::{Deserialize, Serialize};
use tower_sessions::Session;

use crate::{
    AppState,
    config::Config,
    error::AppError,
    identity::{self, Credentials, Role, User},
};

const USER_ID: &str = "user_id";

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
    let user = identity::authenticate(&state.pool, credentials(body)?).await?;
    session.cycle_id().await?;
    session.insert(USER_ID, user.id).await?;
    Ok(Json(user.into()))
}

pub(crate) async fn logout(
    SignedIn(_): SignedIn,
    session: Session,
) -> Result<StatusCode, AppError> {
    session.flush().await?;
    Ok(StatusCode::NO_CONTENT)
}

pub(crate) async fn me(SignedIn(user): SignedIn) -> Json<Profile> {
    Json(user.into())
}

pub(crate) async fn browser_api(
    State(config): State<Arc<Config>>,
    request: Request,
    next: Next,
) -> Result<Response, AppError> {
    if matches!(
        *request.method(),
        Method::POST | Method::PUT | Method::PATCH | Method::DELETE
    ) {
        let mut origins = request.headers().get_all(header::ORIGIN).iter();
        let trusted = origins.next().is_some_and(|origin| {
            config
                .trusted_origins
                .iter()
                .any(|trusted| origin == trusted.as_str())
        });
        if !trusted || origins.next().is_some() {
            return Err(AppError::UntrustedOrigin);
        }
    }
    let mut response = next.run(request).await;
    if response.status() == StatusCode::INTERNAL_SERVER_ERROR
        && !response.headers().contains_key(header::CONTENT_TYPE)
    {
        response = AppError::Internal.into_response();
    }
    response
        .headers_mut()
        .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    Ok(response)
}
