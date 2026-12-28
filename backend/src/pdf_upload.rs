use std::{
    io::{self, Write},
    path::{Path, PathBuf},
};

use axum::{
    Json, Router,
    extract::{DefaultBodyLimit, Multipart, State, multipart::MultipartError},
    http::{StatusCode, header},
    routing::post,
};
use serde::Serialize;
use sqlx::MySqlPool;
use uuid::Uuid;

use crate::{db, error::AppError};

pub const UPLOADS_DIR: &str = "data/uploads";
const MAX_FILE_BYTES: usize = 20 * 1024 * 1024;
const MAX_MULTIPART_BYTES: usize = MAX_FILE_BYTES + 16 * 1024;

#[derive(Clone)]
struct UploadState {
    pool: MySqlPool,
    directory: PathBuf,
}

#[derive(Serialize)]
struct Accepted {
    job_id: u64,
    document_id: Uuid,
}

pub fn router(pool: MySqlPool, directory: PathBuf) -> Router {
    Router::new()
        .route("/documents/pdf", post(upload))
        .layer(DefaultBodyLimit::max(MAX_MULTIPART_BYTES))
        .with_state(UploadState { pool, directory })
}

async fn upload(
    State(state): State<UploadState>,
    body: Result<Multipart, axum::extract::multipart::MultipartRejection>,
) -> Result<(StatusCode, Json<Accepted>), AppError> {
    let mut multipart = body.map_err(|_| invalid_upload())?;
    let mut field = multipart
        .next_field()
        .await
        .map_err(multipart_error)?
        .ok_or_else(invalid_upload)?;
    let name = field
        .file_name()
        .map(|name| name.rsplit(['/', '\\']).next().unwrap_or(name));
    let media_type_ok = match field.content_type() {
        Some(media_type) => media_type
            .split(';')
            .next()
            .is_some_and(|media_type| media_type.eq_ignore_ascii_case("application/pdf")),
        None => {
            !field.headers().contains_key(header::CONTENT_TYPE)
                && name
                    .and_then(|name| Path::new(name).extension())
                    .is_some_and(|ext| ext.eq_ignore_ascii_case("pdf"))
        }
    };
    if field.name() != Some("file") || name.is_none() || !media_type_ok {
        return Err(invalid_upload());
    }
    let original_filename = name
        .map(|name| {
            name.chars()
                .filter(|c| !c.is_control())
                .take(255)
                .collect::<String>()
        })
        .filter(|name| !name.trim().is_empty() && !matches!(name.as_str(), "." | ".."));
    let mut bytes = Vec::new();
    while let Some(chunk) = field.chunk().await.map_err(multipart_error)? {
        if chunk.len() > MAX_FILE_BYTES - bytes.len() {
            return Err(AppError::UploadTooLarge);
        }
        bytes.extend_from_slice(&chunk);
    }
    drop(field);
    if multipart
        .next_field()
        .await
        .map_err(multipart_error)?
        .is_some()
        || !looks_like_pdf(&bytes)
    {
        return Err(invalid_upload());
    }

    let accepted = tokio::spawn(store(state, original_filename, bytes))
        .await
        .map_err(|_| AppError::UploadFailed)??;
    Ok((StatusCode::ACCEPTED, Json(accepted)))
}

fn invalid_upload() -> AppError {
    AppError::BadRequest("expected one PDF file".into())
}

fn multipart_error(error: MultipartError) -> AppError {
    if error.status() == StatusCode::PAYLOAD_TOO_LARGE {
        AppError::UploadTooLarge
    } else {
        invalid_upload()
    }
}

fn looks_like_pdf(bytes: &[u8]) -> bool {
    if !matches!(
        bytes.strip_prefix(b"%PDF-"),
        Some([b'1', b'.', b'0'..=b'7', b'\r' | b'\n', ..] | [b'2', b'.', b'0', b'\r' | b'\n', ..])
    ) {
        return false;
    }
    let tail = &bytes[bytes.len().saturating_sub(1024)..];
    let Some(trailer) = tail.trim_ascii_end().strip_suffix(b"%%EOF") else {
        return false;
    };
    let Some(start) = trailer
        .windows(b"startxref".len())
        .rposition(|part| part == b"startxref")
    else {
        return false;
    };
    let offset = &trailer[start + b"startxref".len()..];
    let Some(offset) = std::str::from_utf8(offset.trim_ascii())
        .ok()
        .filter(|s| s.bytes().all(|b| b.is_ascii_digit()))
        .and_then(|s| s.parse::<usize>().ok())
    else {
        return false;
    };
    let start = bytes.len() - tail.len() + start;
    let Some(xref) = bytes.get(offset..start) else {
        return false;
    };
    if xref
        .strip_prefix(b"xref")
        .is_some_and(|rest| rest.first().is_some_and(u8::is_ascii_whitespace))
    {
        return true;
    }
    let mut tokens = xref[..xref.len().min(128)]
        .split(|b| b.is_ascii_whitespace() || *b == b'<')
        .filter(|token| !token.is_empty());
    tokens
        .next()
        .is_some_and(|token| token.iter().all(u8::is_ascii_digit))
        && tokens
            .next()
            .is_some_and(|token| token.iter().all(u8::is_ascii_digit))
        && tokens.next() == Some(b"obj")
}

async fn store(
    state: UploadState,
    original_filename: Option<String>,
    bytes: Vec<u8>,
) -> Result<Accepted, AppError> {
    let document_id = Uuid::new_v4();
    let path = state.directory.join(format!("{document_id}.pdf"));
    let stored_path = path.to_str().ok_or(AppError::UploadFailed)?;
    let mut tx = state.pool.begin().await.map_err(registration_error)?;
    let job_id = db::pdf::register(
        &mut tx,
        document_id,
        stored_path,
        original_filename.as_deref(),
    )
    .await
    .map_err(registration_error)?;
    let stored = tokio::task::spawn_blocking(move || write_file(&state.directory, &path, &bytes))
        .await
        .map_err(|_| AppError::UploadFailed)?;
    if let Err(error) = stored {
        tracing::error!(kind = ?error.kind(), "could not store PDF upload");
        tx.rollback().await.map_err(registration_error)?;
        return Err(AppError::UploadFailed);
    }
    tx.commit().await.map_err(registration_error)?;
    Ok(Accepted {
        job_id,
        document_id,
    })
}

fn registration_error(error: sqlx::Error) -> AppError {
    let code = error.as_database_error().and_then(|error| error.code());
    tracing::error!(?code, "could not register PDF upload");
    AppError::UploadFailed
}

fn write_file(directory: &Path, path: &Path, bytes: &[u8]) -> io::Result<()> {
    std::fs::create_dir_all(directory)?;
    let mut staged = tempfile::NamedTempFile::new_in(directory)?;
    staged.write_all(bytes)?;
    staged.as_file().sync_all()?;
    staged
        .persist_noclobber(path)
        .map_err(|error| error.error)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn failed_publish_preserves_existing_file_and_removes_staging_file() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join(format!("{}.pdf", Uuid::new_v4()));
        std::fs::write(&path, b"existing").unwrap();

        let error = write_file(directory.path(), &path, b"replacement").unwrap_err();

        assert_eq!(error.kind(), io::ErrorKind::AlreadyExists);
        assert_eq!(std::fs::read(&path).unwrap(), b"existing");
        assert_eq!(std::fs::read_dir(directory.path()).unwrap().count(), 1);
    }
}
