use axum::{
    Json,
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde_json::json;

use crate::{audit::AuditError, identity::IdentityError, python::PythonError};

#[derive(Debug, thiserror::Error)]
pub enum AppError {
    #[error("sign in required")]
    Unauthorized,
    #[error("admin role required")]
    Forbidden,
    #[error("untrusted request Origin")]
    UntrustedOrigin,
    #[error("internal error")]
    Internal,
    #[error(transparent)]
    Session(#[from] tower_sessions::session::Error),
    #[error(transparent)]
    Identity(#[from] IdentityError),
    #[error("job already running")]
    JobRunning,
    #[error("PDF job cannot be retried")]
    JobNotRetryable,
    #[error("import interrupted without a resolved PMID list")]
    ImportUnresolved,
    #[error("not found")]
    NotFound,
    #[error("method not allowed")]
    MethodNotAllowed,
    #[error("invalid paging")]
    InvalidPaging,
    #[error(transparent)]
    Audit(#[from] AuditError),
    #[error("invalid request: {0}")]
    BadRequest(String),
    #[error("PDF upload exceeded its size limit")]
    UploadTooLarge,
    #[error("could not store PDF upload")]
    UploadFailed,
    #[error("could not delete PDF")]
    DeleteFile,
    #[error("database failure")]
    Database(#[from] sqlx::Error),
    #[error(transparent)]
    Ai(#[from] PythonError),
}

impl IntoResponse for AppError {
    fn into_response(self) -> Response {
        let (status, code, message) = match &self {
            Self::Unauthorized => (
                StatusCode::UNAUTHORIZED,
                "unauthorized",
                "Sign in required.",
            ),
            Self::Forbidden => (StatusCode::FORBIDDEN, "forbidden", "Admin role required."),
            Self::UntrustedOrigin => (
                StatusCode::FORBIDDEN,
                "untrusted_origin",
                "Untrusted request Origin.",
            ),
            Self::Identity(
                error @ (IdentityError::InvalidEmail | IdentityError::InvalidPassword),
            ) => (
                StatusCode::UNPROCESSABLE_ENTITY,
                "invalid_registration",
                match error {
                    IdentityError::InvalidEmail => "Enter a valid email address",
                    _ => "Password must contain 12–128 characters",
                },
            ),
            Self::Identity(IdentityError::InvalidCredentials) => (
                StatusCode::UNAUTHORIZED,
                "invalid_credentials",
                "Wrong email or password",
            ),
            Self::Identity(IdentityError::DuplicateEmail) => (
                StatusCode::CONFLICT,
                "duplicate_email",
                "Email is already registered",
            ),
            Self::Identity(_) | Self::Session(_) | Self::Internal => {
                tracing::error!(error = %self, "authentication operation failed");
                (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    "internal_error",
                    "An internal error occurred.",
                )
            }
            Self::JobRunning => (
                StatusCode::CONFLICT,
                "job_running",
                "This job is already running.",
            ),
            Self::JobNotRetryable => (
                StatusCode::CONFLICT,
                "job_not_retryable",
                "This PDF job cannot be retried.",
            ),
            Self::ImportUnresolved => (
                StatusCode::CONFLICT,
                "import_unresolved",
                "No PMID list was saved before interruption. Start a new import.",
            ),
            Self::NotFound => (StatusCode::NOT_FOUND, "not_found", "Not found."),
            Self::MethodNotAllowed => (
                StatusCode::METHOD_NOT_ALLOWED,
                "method_not_allowed",
                "Method not allowed.",
            ),
            Self::InvalidPaging => (StatusCode::BAD_REQUEST, "bad_request", "Invalid paging."),
            Self::Audit(error) => {
                tracing::error!(%error, "audit operation failed");
                (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    "internal_error",
                    "An internal error occurred.",
                )
            }
            Self::BadRequest(_) => (
                StatusCode::UNPROCESSABLE_ENTITY,
                "bad_request",
                "Invalid request.",
            ),
            Self::UploadTooLarge => (
                StatusCode::PAYLOAD_TOO_LARGE,
                "upload_too_large",
                "PDF uploads must not exceed 20 MiB.",
            ),
            Self::UploadFailed => (
                StatusCode::INTERNAL_SERVER_ERROR,
                "internal_error",
                "An internal error occurred.",
            ),
            Self::DeleteFile => (
                StatusCode::INTERNAL_SERVER_ERROR,
                "document_file_delete_failed",
                "The saved PDF could not be removed. Retry document deletion.",
            ),
            Self::Database(source) => {
                tracing::error!(?source, "database operation failed");
                (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    "internal_error",
                    "An internal error occurred.",
                )
            }
            Self::Ai(error) => {
                tracing::warn!(%error, "Python call failed");
                match error {
                    PythonError::Timeout(_) => (
                        StatusCode::GATEWAY_TIMEOUT,
                        "ai_timeout",
                        "The AI service took too long to respond.",
                    ),
                    PythonError::Unavailable(_) => (
                        StatusCode::BAD_GATEWAY,
                        "ai_unavailable",
                        "The AI service is not responding.",
                    ),
                    PythonError::Http { status, .. } if status.is_client_error() => (
                        StatusCode::UNPROCESSABLE_ENTITY,
                        "ai_rejected",
                        "The AI service rejected the request.",
                    ),
                    PythonError::Http { .. } | PythonError::DeleteRejected(_) => (
                        StatusCode::BAD_GATEWAY,
                        "ai_failure",
                        "The AI service could not complete the request.",
                    ),
                    PythonError::InvalidResponse(_) | PythonError::InvalidAnswer(_) => (
                        StatusCode::BAD_GATEWAY,
                        "ai_invalid_response",
                        "The AI service did not return a valid response.",
                    ),
                }
            }
        };
        let body = json!({ "error": { "code": code, "message": message } });
        (status, Json(body)).into_response()
    }
}
