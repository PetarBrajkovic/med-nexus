use std::{
    collections::HashSet,
    io::{self, Write},
    path::{Path, PathBuf},
    sync::Arc,
};

use axum::{
    Json, Router,
    extract::{DefaultBodyLimit, Multipart, State, multipart::MultipartError},
    http::{StatusCode, header},
    routing::post,
};
use laminapdf_cos::{ByteSource, Document, Limits, OpenOptions};
use laminapdf_syntax::{IndirectHead, ObjRef, Object, Parser, Token};
use serde::Serialize;
use uuid::Uuid;

use crate::{
    AppState,
    audit::{self, Event},
    auth::SignedIn,
    db,
    error::AppError,
};

pub const UPLOADS_DIR: &str = "data/uploads";
const MAX_FILE_BYTES: usize = 20 * 1024 * 1024;
const MAX_MULTIPART_BYTES: usize = MAX_FILE_BYTES + 16 * 1024;
const MAX_PAGE_TREE_LEVELS: usize = 64;
const MAX_PAGE_TREE_NODES: usize = 10_000;

#[derive(Clone)]
struct UploadDirectory(PathBuf);

#[derive(Serialize)]
pub(crate) struct Accepted {
    pub job_id: u64,
    pub document_id: Uuid,
}

pub(crate) fn router(directory: PathBuf) -> Router<AppState> {
    Router::new()
        .route("/documents/pdf", post(upload))
        .layer(DefaultBodyLimit::max(MAX_MULTIPART_BYTES))
        .layer(axum::Extension(UploadDirectory(directory)))
}

async fn upload(
    SignedIn(user): SignedIn,
    State(state): State<AppState>,
    axum::Extension(directory): axum::Extension<UploadDirectory>,
    body: Result<Multipart, axum::extract::multipart::MultipartRejection>,
) -> Result<(StatusCode, Json<Accepted>), AppError> {
    let mut multipart = body.map_err(|_| invalid_upload())?;
    let mut field = multipart
        .next_field()
        .await
        .map_err(multipart_error)?
        .ok_or_else(invalid_upload)?;
    let form_data = field
        .headers()
        .get(header::CONTENT_DISPOSITION)
        .and_then(|value| value.as_bytes().split(|&b| b == b';').next())
        .is_some_and(|kind| kind.trim_ascii().eq_ignore_ascii_case(b"form-data"));
    if !form_data {
        return Err(invalid_upload());
    }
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
                    .and_then(|name| name.as_bytes().last_chunk::<4>())
                    .is_some_and(|suffix| suffix.eq_ignore_ascii_case(b".pdf"))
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
    {
        return Err(invalid_upload());
    }

    let bytes = tokio::task::spawn_blocking(move || {
        let bytes = Arc::new(bytes);
        check_pdf_structure(Arc::clone(&bytes)).map(|()| bytes)
    })
    .await
    .map_err(|_| AppError::UploadFailed)?
    .ok_or_else(invalid_upload)?;
    let accepted = tokio::spawn(store(
        state.pool,
        directory.0,
        user.id,
        original_filename,
        bytes,
    ))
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

fn check_pdf_structure(bytes: Arc<Vec<u8>>) -> Option<()> {
    let limits = Limits::new()
        .with_max_nesting_depth(64)
        .with_max_xref_sections(32)
        .with_max_stream_decoded(8 * 1024 * 1024)
        .with_max_decoded_total(16 * 1024 * 1024);
    let xref = final_xref(&bytes)?;
    if !xref.starts_with(b"xref") {
        let mut parser = Parser::new(xref, 0).with_limits(&limits);
        let IndirectHead::Stream(stream) = parser.indirect_head(&mut |_| None).ok()? else {
            return None;
        };
        if stream.dict.get_name("Type") != Some(b"XRef") {
            return None;
        }
        let end = stream.declared_end()?;
        let lexer = parser.lexer();
        lexer.set_pos(end);
        if !matches!(lexer.next_token(), Ok(Token::Keyword(b"endstream")))
            || !matches!(lexer.next_token(), Ok(Token::Keyword(b"endobj")))
            || !matches!(lexer.next_token(), Ok(Token::Eof))
        {
            return None;
        }
    }

    let options = OpenOptions::new().with_limits(limits).with_strict(true);
    let source: Arc<dyn ByteSource> = bytes;
    let pdf = Document::open(source, options).ok()?;
    let trailer = pdf.trailer();
    trailer.get_int("Size").filter(|&size| size > 0)?;
    trailer.get("Root")?.as_ref()?;
    let catalog = pdf.catalog().ok()?;
    if catalog.get_name("Type") != Some(b"Catalog") {
        return None;
    }
    let root = catalog.get("Pages")?.as_ref()?;
    check_page_tree(&pdf, root, None, 0, &mut HashSet::new()).map(|_| ())
}

fn check_page_tree(
    pdf: &Document,
    node: ObjRef,
    parent: Option<ObjRef>,
    depth: usize,
    seen: &mut HashSet<ObjRef>,
) -> Option<usize> {
    if depth >= MAX_PAGE_TREE_LEVELS || seen.len() >= MAX_PAGE_TREE_NODES || !seen.insert(node) {
        return None;
    }
    if pdf.base_generation(node.num) != Some(node.gen_nr) {
        return None;
    }
    let object = pdf.object(node.num).ok()?;
    let Object::Dict(dict) = object.as_ref() else {
        return None;
    };
    if parent.is_some() && dict.get("Parent").and_then(Object::as_ref) != parent {
        return None;
    }
    match dict.get_name("Type")? {
        b"Page" if parent.is_some() => Some(1),
        b"Pages" => {
            let count = usize::try_from(pdf.deref(dict.get("Count")?).ok()?.as_int()?).ok()?;
            let kids = pdf.deref(dict.get("Kids")?).ok()?;
            let kids = kids.as_array()?;
            if kids.is_empty()
                || kids.len() > count
                || kids.len() > MAX_PAGE_TREE_NODES - seen.len()
            {
                return None;
            }
            let leaves = kids.iter().try_fold(0, |leaves, kid| {
                let leaves =
                    leaves + check_page_tree(pdf, kid.as_ref()?, Some(node), depth + 1, seen)?;
                (leaves <= count).then_some(leaves)
            })?;
            (leaves == count).then_some(leaves)
        }
        _ => None,
    }
}

fn final_xref(bytes: &[u8]) -> Option<&[u8]> {
    if !matches!(
        bytes.strip_prefix(b"%PDF-"),
        Some([b'1', b'.', b'0'..=b'7', b'\r' | b'\n', ..] | [b'2', b'.', b'0', b'\r' | b'\n', ..])
    ) {
        return None;
    }
    let tail = &bytes[bytes.len().saturating_sub(1024)..];
    let trailer = tail.trim_ascii_end().strip_suffix(b"%%EOF")?;
    let start = trailer
        .windows(b"startxref".len())
        .rposition(|part| part == b"startxref")?;
    let offset = trailer[start + b"startxref".len()..].trim_ascii();
    if !offset.iter().all(u8::is_ascii_digit) {
        return None;
    }
    let offset = std::str::from_utf8(offset).ok()?.parse::<usize>().ok()?;
    bytes.get(offset..bytes.len() - tail.len() + start)
}

pub(crate) fn saved_path(directory: &Path, document_id: Uuid) -> PathBuf {
    directory.join(format!("{document_id}.pdf"))
}

async fn store(
    pool: sqlx::MySqlPool,
    directory: PathBuf,
    actor: u64,
    original_filename: Option<String>,
    bytes: Arc<Vec<u8>>,
) -> Result<Accepted, AppError> {
    let document_id = Uuid::new_v4();
    let path = saved_path(&directory, document_id);
    let stored_path = path.to_str().ok_or(AppError::UploadFailed)?;
    let mut tx = pool.begin().await.map_err(registration_error)?;
    let job_id = db::pdf::register(
        &mut tx,
        document_id,
        stored_path,
        original_filename.as_deref(),
        actor,
    )
    .await
    .map_err(registration_error)?;
    audit::append(&mut *tx, Event::PdfUploaded { actor, document_id }).await?;
    let stored = tokio::task::spawn_blocking(move || write_file(&directory, &path, &bytes))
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
