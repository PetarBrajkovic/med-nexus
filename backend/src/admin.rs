use std::{
    io,
    path::{Path as FilePath, PathBuf},
};

use axum::{
    Extension, Json, Router,
    extract::{Path, State, rejection::PathRejection},
    http::StatusCode,
    routing::{delete, get, post},
};
use serde::Serialize;
use uuid::Uuid;

use crate::{
    AppState,
    audit::{self, Event},
    auth::Admin,
    db::documents::{self, Deletion, DocumentListing, Source},
    error::AppError,
    identity::{self, Role, User},
    imports::PUBMED_WRITER,
    pdf_upload,
    python::PythonError,
};

#[derive(Clone)]
struct UploadDirectory(PathBuf);

pub(crate) fn router(uploads: PathBuf) -> Router<AppState> {
    Router::new()
        .route("/admin/users", get(users))
        .route("/admin/users/{id}/promote", post(promote))
        .route("/admin/documents", get(list_documents))
        .route("/admin/documents/{id}", delete(delete_document))
        .layer(Extension(UploadDirectory(uploads)))
}

#[derive(Serialize)]
struct UserListing {
    id: String,
    email: String,
    role: Role,
}

#[derive(Serialize)]
struct Users {
    users: Vec<UserListing>,
}

async fn users(Admin(_): Admin, State(state): State<AppState>) -> Result<Json<Users>, AppError> {
    let users = identity::list_users(&state.pool)
        .await?
        .into_iter()
        .map(|User { id, email, role }| UserListing {
            id: id.to_string(),
            email,
            role,
        })
        .collect();
    Ok(Json(Users { users }))
}

async fn promote(
    Admin(user): Admin,
    State(state): State<AppState>,
    path: Result<Path<u64>, PathRejection>,
) -> Result<StatusCode, AppError> {
    let Path(id) = path.map_err(|error| AppError::BadRequest(error.to_string()))?;
    if !identity::promote(&state.pool, user.id, id).await? {
        return Err(AppError::NotFound);
    }
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Serialize)]
struct Documents {
    documents: Vec<DocumentListing>,
}

async fn list_documents(
    Admin(_): Admin,
    State(state): State<AppState>,
) -> Result<Json<Documents>, AppError> {
    Ok(Json(Documents {
        documents: documents::list(&state.pool).await?,
    }))
}

async fn delete_document(
    Admin(user): Admin,
    State(state): State<AppState>,
    Extension(uploads): Extension<UploadDirectory>,
    path: Result<Path<Uuid>, PathRejection>,
) -> Result<StatusCode, AppError> {
    let Path(id) = path.map_err(|error| AppError::BadRequest(error.to_string()))?;
    let Some(source) = documents::source(&state.pool, id).await? else {
        return Ok(StatusCode::NO_CONTENT);
    };
    let file_path = {
        let _writer = if source == Source::Pubmed {
            Some(PUBMED_WRITER.try_lock().map_err(|_| AppError::JobRunning)?)
        } else {
            None
        };
        match documents::begin_deletion(&state.pool, id).await? {
            Deletion::Missing => return Ok(StatusCode::NO_CONTENT),
            Deletion::Busy => return Err(AppError::JobRunning),
            Deletion::Ready { file_path } => file_path,
        }
    };

    state
        .python
        .delete_document(id)
        .await
        .map_err(|error| match error {
            PythonError::DeleteRejected(StatusCode::CONFLICT) => AppError::JobRunning,
            other => other.into(),
        })?;
    if source == Source::Pdf {
        let path = pdf_upload::saved_path(&uploads.0, id);
        if file_path
            .as_deref()
            .is_some_and(|saved| path != FilePath::new(saved))
        {
            tracing::error!(document_id = %id, "saved PDF path does not match the upload location");
            return Err(AppError::DeleteFile);
        }
        if let Err(error) = tokio::fs::remove_file(path).await
            && error.kind() != io::ErrorKind::NotFound
        {
            tracing::error!(document_id = %id, kind = ?error.kind(), "could not delete PDF");
            return Err(AppError::DeleteFile);
        }
    }
    let mut tx = state.pool.begin().await?;
    if documents::finish_deletion(&mut tx, id).await? {
        audit::append(
            &mut *tx,
            Event::DocumentDeleted {
                actor: user.id,
                document_id: id,
            },
        )
        .await?;
    }
    tx.commit().await?;
    Ok(StatusCode::NO_CONTENT)
}
