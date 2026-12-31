mod common;

use std::{fmt::Write as _, fs, io::Write, path::Path};

use axum::{
    Router,
    body::{Body, to_bytes},
    http::{Request, StatusCode, header},
};
use backend::{
    app_with_uploads,
    db::{
        self,
        pdf::{PdfSummary, SectionSummary, find_summary, save_summary},
    },
    identity::Role,
    pdf_upload,
};
use serde_json::{Value, json};
use sqlx::MySqlPool;
use tempfile::TempDir;
use tower::ServiceExt;
use uuid::Uuid;

const LIMIT: usize = 20_971_520;
const BOUNDARY: &str = "test-boundary";

const CATALOG: &str = "<< /Type /Catalog /Pages 2 0 R >>";
const PAGES: &str = "<< /Type /Pages /Count 1 /Kids [3 0 R] >>";
const CONTENTS: &str = "<< /Length 37 >>\nstream\nBT /F1 12 Tf 10 10 Td (Example) Tj ET\nendstream";

fn sample_pdf_objects(
    version: &str,
    catalog: &str,
    pages: &str,
    contents: &str,
) -> (Vec<u8>, Vec<usize>) {
    pdf_objects(
        version,
        &[
            catalog,
            pages,
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            contents,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ],
    )
}

fn pdf_objects(version: &str, objects: &[impl AsRef<str>]) -> (Vec<u8>, Vec<usize>) {
    let mut pdf = format!("%PDF-{version}\n").into_bytes();
    let mut offsets = Vec::new();
    for (index, content) in objects.iter().enumerate() {
        offsets.push(pdf.len());
        writeln!(pdf, "{} 0 obj\n{}\nendobj", index + 1, content.as_ref()).unwrap();
    }
    (pdf, offsets)
}

fn sample_pdf(target_len: Option<usize>) -> Vec<u8> {
    classic_pdf(CATALOG, PAGES, CONTENTS, target_len)
}

fn classic_pdf(catalog: &str, pages: &str, contents: &str, target_len: Option<usize>) -> Vec<u8> {
    let (pdf, offsets) = sample_pdf_objects("1.4", catalog, pages, contents);
    classic_xref(pdf, offsets, target_len)
}

fn classic_xref(mut pdf: Vec<u8>, offsets: Vec<usize>, target_len: Option<usize>) -> Vec<u8> {
    let size = offsets.len() + 1;
    let mut xref = format!("xref\n0 {size}\n0000000000 65535 f \n").into_bytes();
    for offset in offsets {
        writeln!(xref, "{offset:010} 00000 n ").unwrap();
    }
    write!(xref, "trailer\n<< /Root 1 0 R /Size {size} >>\nstartxref\n").unwrap();
    if let Some(len) = target_len {
        let digits = 8;
        let padding_end = len - xref.len() - digits - b"\n%%EOF\n".len();
        pdf.push(b'%');
        pdf.resize(padding_end - 1, b' ');
        pdf.push(b'\n');
    }
    let offset = pdf.len();
    pdf.extend_from_slice(&xref);
    write!(pdf, "{offset}\n%%EOF\n").unwrap();
    assert!(target_len.is_none_or(|expected| expected == pdf.len()));
    pdf
}

fn part(name: &str, filename: &str, mime: Option<&str>, file: &[u8]) -> Vec<u8> {
    let mut body = format!(
        "--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{filename}\"\r\n"
    ).into_bytes();
    if let Some(mime) = mime {
        write!(body, "Content-Type: {mime}\r\n").unwrap();
    }
    body.extend_from_slice(b"\r\n");
    body.extend_from_slice(file);
    body.extend_from_slice(b"\r\n");
    body
}

fn pdf_part(file: &[u8]) -> Vec<u8> {
    part("file", "sample.pdf", Some("application/pdf"), file)
}

fn finish(body: &mut Vec<u8>) {
    write!(body, "--{BOUNDARY}--\r\n").unwrap();
}

async fn router(pool: &MySqlPool, directory: &Path) -> Router {
    let state = common::state(pool.clone(), Path::new("."), "http://127.0.0.1:1");
    common::signed_in(app_with_uploads(state, directory.into()), pool, Role::User).await
}

async fn send(api: Router, body: Vec<u8>, expected: StatusCode) -> Value {
    let req = Request::post("/api/documents/pdf")
        .header(
            header::CONTENT_TYPE,
            format!("multipart/form-data; boundary={BOUNDARY}"),
        )
        .body(Body::from(body))
        .unwrap();
    let res = api.oneshot(req).await.unwrap();
    assert_eq!(res.status(), expected);
    assert_eq!(res.headers()[header::CONTENT_TYPE], "application/json");
    serde_json::from_slice(&to_bytes(res.into_body(), 4096).await.unwrap()).unwrap()
}

async fn upload(api: Router, mut body: Vec<u8>, expected: StatusCode) -> Value {
    finish(&mut body);
    send(api, body, expected).await
}

async fn assert_counts(pool: &MySqlPool, count: i64) {
    let counts: (i64, i64) = sqlx::query_as(
        "SELECT (SELECT COUNT(*) FROM ingest_jobs), (SELECT COUNT(*) FROM documents)",
    )
    .fetch_one(pool)
    .await
    .unwrap();
    assert_eq!(counts, (count, count));
}

#[sqlx::test]
async fn unsafe_name_cannot_choose_the_path_and_the_job_is_queued(pool: MySqlPool) {
    let root = TempDir::new().unwrap();
    let directory = root.path().join(pdf_upload::UPLOADS_DIR);
    let file = sample_pdf(None);
    let reply = upload(
        router(&pool, &directory).await,
        part("file", "../..\\sentinel.PDF", None, &file),
        StatusCode::ACCEPTED,
    )
    .await;
    let id: Uuid = serde_json::from_value(reply["document_id"].clone()).unwrap();
    let job_id = reply["job_id"].as_u64().unwrap();
    assert_eq!(reply, json!({"job_id": job_id, "document_id": id}));
    let path = directory.join(format!("{id}.pdf"));
    assert_eq!(fs::read(&path).unwrap(), file);
    assert_eq!(fs::read_dir(&directory).unwrap().count(), 1);
    assert!(!root.path().join("sentinel.PDF").exists());

    let document = db::documents::find_by_id(&pool, id).await.unwrap().unwrap();
    assert_eq!(document.source, db::documents::Source::Pdf);
    assert_eq!(document.status, db::documents::DocumentStatus::Pending);
    assert_eq!(document.pmid, None);
    let saved: (u64, String, String) = sqlx::query_as(
        "SELECT ingest_job_id, file_path, original_filename FROM documents WHERE id = ?",
    )
    .bind(id)
    .fetch_one(&pool)
    .await
    .unwrap();
    assert_eq!(
        saved,
        (job_id, path.to_str().unwrap().into(), "sentinel.PDF".into())
    );
    let job: (String, String, Value, u32) = sqlx::query_as(
        "SELECT CAST(kind AS CHAR), CAST(status AS CHAR), params, total FROM ingest_jobs WHERE id = ?",
    ).bind(job_id).fetch_one(&pool).await.unwrap();
    assert_eq!(
        job,
        ("pdf".into(), "queued".into(), json!({"document_id":id}), 1)
    );
    let actors: (String, String) = sqlx::query_as(
        "SELECT uploader.email, starter.email FROM documents d
         JOIN ingest_jobs j ON j.id = d.ingest_job_id
         JOIN users uploader ON uploader.id = d.uploaded_by
         JOIN users starter ON starter.id = j.started_by WHERE d.id = ?",
    )
    .bind(id)
    .fetch_one(&pool)
    .await
    .unwrap();
    assert_eq!(
        actors,
        (
            "fixture-user@example.org".into(),
            "fixture-user@example.org".into()
        )
    );
    let events = backend::audit::list(&pool, 1, 20).await.unwrap().items;
    let [event] = events.as_slice() else {
        panic!("expected one upload");
    };
    let actor_id = sqlx::query_scalar("SELECT uploaded_by FROM documents WHERE id = ?")
        .bind(id)
        .fetch_one(&pool)
        .await
        .unwrap();
    assert_eq!(event.actor_user_id, Some(actor_id));
    assert_eq!(event.action, "pdf_uploaded");
    assert_eq!(event.target_type.as_deref(), Some("document"));
    assert_eq!(event.target_id, Some(id.to_string()));
    assert_eq!(event.details, json!({}));
    assert_eq!(db::interrupt_running(&pool).await.unwrap(), 0);
    assert_counts(&pool, 1).await;
}

#[sqlx::test]
async fn invalid_multipart_and_invalid_pdfs_never_write(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let file = sample_pdf(None);
    let mut extra = pdf_part(&file);
    extra.extend(pdf_part(&file));
    for body in [
        Vec::new(),
        pdf_part(b""),
        pdf_part(b"%PDF-1.4\nnot a PDF\nstartxref\n9\n%%EOF\n"),
        pdf_part(&file[..file.len() - 10]),
        part("wrong", "test.pdf", Some("application/pdf"), &file),
        part("file", "test.txt", None, &file),
        part("file", "test.pdf", Some("text/plain"), &file),
        part("file", "test.pdf", Some("not-a-mime"), &file),
        extra,
    ] {
        let result = upload(
            router(&pool, temp.path()).await,
            body,
            StatusCode::UNPROCESSABLE_ENTITY,
        )
        .await;
        assert_eq!(result["error"]["code"], "bad_request");
    }
    send(
        router(&pool, temp.path()).await,
        pdf_part(&file),
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;
    assert_counts(&pool, 0).await;
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);
}

#[sqlx::test]
async fn invalid_startxref_targets_never_write(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    for target in [
        "xref\n",
        "xref\n0 1\ntrailer\n<< /Size 1 >>\n",
        "xref\n0 2\n0000000000 65535 f \ntrailer\n<< /Size 2 >>\n",
        "1 0 obj\n<< /Type /Catalog >>\nendobj\n",
        "1 0 obj\n<< /Type /XRef /Size 1 /W [1 2 1] >>\nendobj\n",
        "1 0 obj\n<< /Type /XRef /Length 4 >>\nstream\ndata\nendstream\nendobj\n",
        "1 0 obj\n<< /Type /XRef /Size 1 /W [1 2 1] /Length 4 >>\nstream\ndata\nendobj\n",
        "1 0 obj\n<< /Note (abc (/Type /XRef)) /Meta <</Type/XRef>> /Size 1 /W [1 2 1] /Length 4 >>\nstream\ndata\nendstream\nendobj\n",
    ] {
        let mut file = b"%PDF-1.5\n".to_vec();
        let offset = file.len();
        write!(file, "{target}startxref\n{offset}\n%%EOF\n").unwrap();
        let result = upload(
            router(&pool, temp.path()).await,
            pdf_part(&file),
            StatusCode::UNPROCESSABLE_ENTITY,
        )
        .await;
        assert_eq!(result["error"]["code"], "bad_request");
    }
    assert_counts(&pool, 0).await;
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);
}

#[sqlx::test]
async fn invalid_trailer_or_catalog_never_writes(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let valid = sample_pdf(None);
    let trailer = valid
        .windows(8)
        .position(|bytes| bytes == b"trailer\n")
        .unwrap();
    let startxref = valid
        .windows(9)
        .position(|bytes| bytes == b"startxref")
        .unwrap();
    for dictionary in [
        "<< /Size 6 /Root 1 0 R",
        "<< /Size 6 >>",
        "<< /Size 6 /Root 5 0 R >>",
        "<< /Size 6 /Root 1 1 R >>",
    ] {
        let mut file = valid[..trailer].to_vec();
        writeln!(file, "trailer\n{dictionary}").unwrap();
        file.extend_from_slice(&valid[startxref..]);
        let result = upload(
            router(&pool, temp.path()).await,
            pdf_part(&file),
            StatusCode::UNPROCESSABLE_ENTITY,
        )
        .await;
        assert_eq!(result["error"]["code"], "bad_request");
    }
    assert_counts(&pool, 0).await;
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);
}

#[sqlx::test]
async fn catalog_with_missing_page_tree_never_writes(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let file = classic_pdf("<< /Type /Catalog /Pages 6 0 R >>", PAGES, CONTENTS, None);
    let result = upload(
        router(&pool, temp.path()).await,
        pdf_part(&file),
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;
    assert_eq!(result["error"]["code"], "bad_request");
    assert_counts(&pool, 0).await;
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);
}

#[sqlx::test]
async fn malformed_page_tree_root_never_writes(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    for pages in [
        "<< /Type /Pages >>",
        "<< /Type /Pages /Count 1 >>",
        "<< /Type /Pages /Kids [3 0 R] >>",
        "<< /Type /Pages /Count (1) /Kids [3 0 R] >>",
        "<< /Type /Pages /Count 0 /Kids [3 0 R] >>",
        "<< /Type /Pages /Count -1 /Kids [3 0 R] >>",
        "<< /Type /Pages /Count 1 /Kids /Invalid >>",
        "<< /Type /Pages /Count 1 /Kids [] >>",
    ] {
        let file = classic_pdf(CATALOG, pages, CONTENTS, None);
        let result = upload(
            router(&pool, temp.path()).await,
            pdf_part(&file),
            StatusCode::UNPROCESSABLE_ENTITY,
        )
        .await;
        assert_eq!(result["error"]["code"], "bad_request", "{pages}");
    }
    assert_counts(&pool, 0).await;
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);
}

#[sqlx::test]
async fn malformed_page_tree_children_never_write(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let directory = temp.path().join("uploads");
    for pages in [
        "<< /Type /Pages /Count 2 /Kids [null 3 0 R] >>",
        "<< /Type /Pages /Count 1 /Kids [6 0 R] >>",
        "<< /Type /Pages /Count 1 /Kids [3 1 R] >>",
        "<< /Type /Pages /Count 1 /Kids [5 0 R] >>",
        "<< /Type /Pages /Count 1 /Kids [<< /Type /Page /Parent 2 0 R >>] >>",
        "<< /Type /Pages /Count 1 /Kids [2 0 R] >>",
        "<< /Type /Pages /Count 2 /Kids [3 0 R 3 0 R] >>",
        "<< /Type /Pages /Count 2 /Kids [3 0 R] >>",
    ] {
        let file = classic_pdf(CATALOG, pages, CONTENTS, None);
        let result = upload(
            router(&pool, &directory).await,
            pdf_part(&file),
            StatusCode::UNPROCESSABLE_ENTITY,
        )
        .await;
        assert_eq!(result["error"]["code"], "bad_request", "{pages}");
    }
    assert_counts(&pool, 0).await;
    assert!(!directory.exists());
}

fn pdf_with_page_tree(objects: &[impl AsRef<str>]) -> Vec<u8> {
    let (pdf, offsets) = pdf_objects("1.4", objects);
    classic_xref(pdf, offsets, None)
}

#[sqlx::test]
async fn upload_checks_nested_counts_and_preserves_blank_pages(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let directory = temp.path().join("uploads");
    let mut objects = [
        CATALOG,
        "<< /Type /Pages /Count 2 /Kids [3 0 R] /MediaBox [0 0 200 200] >>",
        "<< /Type /Pages /Parent 2 0 R /Count 1 /Kids [4 0 R 5 0 R] >>",
        "<< /Type /Page /Parent 3 0 R >>",
        "<< /Type /Page /Parent 3 0 R /Contents 6 0 R /Resources << /Font << /F1 7 0 R >> >> >>",
        CONTENTS,
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ];
    upload(
        router(&pool, &directory).await,
        pdf_part(&pdf_with_page_tree(&objects)),
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;
    objects[2] = "<< /Type /Pages /Parent 2 0 R /Count 2 /Kids [4 0 R 5 0 R] >>";
    let blank = objects[3];
    objects[3] = "<< /Type /Page /Parent 2 0 R >>";
    upload(
        router(&pool, &directory).await,
        pdf_part(&pdf_with_page_tree(&objects)),
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;
    assert_counts(&pool, 0).await;
    assert!(!directory.exists());

    objects[3] = blank;
    let file = pdf_with_page_tree(&objects);
    let reply = upload(
        router(&pool, &directory).await,
        pdf_part(&file),
        StatusCode::ACCEPTED,
    )
    .await;
    let id = reply["document_id"].as_str().unwrap();
    assert_eq!(fs::read(directory.join(format!("{id}.pdf"))).unwrap(), file);
    assert_counts(&pool, 1).await;
}

#[sqlx::test]
async fn page_tree_over_depth_or_node_budget_never_writes(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let directory = temp.path().join("uploads");
    let mut deep = vec![CATALOG.to_owned(), PAGES.to_owned()];
    for n in 3..=65 {
        deep.push(format!(
            "<< /Type /Pages /Parent {} 0 R /Count 1 /Kids [{} 0 R] >>",
            n - 1,
            n + 1,
        ));
    }
    deep.push("<< /Type /Page /Parent 65 0 R /MediaBox [0 0 200 200] >>".to_owned());

    let mut kids = String::new();
    for n in 3..=10_002 {
        write!(kids, "{n} 0 R ").unwrap();
    }
    let mut wide = vec![
        CATALOG.to_owned(),
        format!("<< /Type /Pages /Count 10000 /Kids [{kids}] /MediaBox [0 0 200 200] >>"),
    ];
    wide.resize(10_002, "<< /Type /Page /Parent 2 0 R >>".to_owned());

    for objects in [deep, wide] {
        upload(
            router(&pool, &directory).await,
            pdf_part(&pdf_with_page_tree(&objects)),
            StatusCode::UNPROCESSABLE_ENTITY,
        )
        .await;
    }
    assert_counts(&pool, 0).await;
    assert!(!directory.exists());
}

#[sqlx::test]
async fn missing_mime_accepts_bare_pdf_suffix_but_still_checks_bytes(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let directory = temp.path().join("uploads");
    upload(
        router(&pool, &directory).await,
        part("file", ".pdf", None, b"not a PDF"),
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;
    assert_counts(&pool, 0).await;
    assert!(!directory.exists());

    let file = sample_pdf(None);
    for name in [".pdf", ".PdF"] {
        let reply = upload(
            router(&pool, &directory).await,
            part("file", name, None, &file),
            StatusCode::ACCEPTED,
        )
        .await;
        let id = reply["document_id"].as_str().unwrap();
        assert_eq!(fs::read(directory.join(format!("{id}.pdf"))).unwrap(), file);
    }
    assert_counts(&pool, 2).await;
}

#[sqlx::test]
async fn page_content_is_not_decoded_at_upload(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let file = classic_pdf(
        CATALOG,
        PAGES,
        "<< /Length 4 /Filter /FlateDecode >>\nstream\ndata\nendstream",
        None,
    );
    upload(
        router(&pool, temp.path()).await,
        pdf_part(&file),
        StatusCode::ACCEPTED,
    )
    .await;
    assert_counts(&pool, 1).await;
}

#[sqlx::test]
async fn catalog_over_nesting_budget_never_writes(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let catalog = format!(
        "<< /Type /Catalog /Pages 2 0 R /Example {}0{} >>",
        "[".repeat(80),
        "]".repeat(80)
    );
    let file = classic_pdf(&catalog, PAGES, CONTENTS, None);
    let result = upload(
        router(&pool, temp.path()).await,
        pdf_part(&file),
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;
    assert_eq!(result["error"]["code"], "bad_request");
    assert_counts(&pool, 0).await;
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);
}

fn xref_stream_pdf(type_entry: &str) -> Vec<u8> {
    let (mut file, mut offsets) = sample_pdf_objects("1.5", CATALOG, PAGES, CONTENTS);
    let xref_offset = file.len();
    offsets.push(xref_offset);
    write!(
        file,
        "6 0 obj\n<</Size 7/Root 1 0 R/W[1 2 2]{type_entry}/Length 35>>\nstream\n"
    )
    .unwrap();
    file.extend_from_slice(&[0, 0, 0, 255, 255]);
    for offset in offsets {
        file.push(1);
        file.extend_from_slice(&u16::try_from(offset).unwrap().to_be_bytes());
        file.extend_from_slice(&[0, 0]);
    }
    write!(
        file,
        "\nendstream\nendobj\nstartxref\n{xref_offset}\n%%EOF\n"
    )
    .unwrap();
    file
}

#[sqlx::test]
async fn accepts_xref_stream_with_escaped_names(pool: MySqlPool) {
    let file = xref_stream_pdf("/Ty#70e/X#52ef");
    if let Some(path) = std::env::var_os("MEDNEXUS_PDF_FIXTURE_OUT") {
        fs::File::create_new(path)
            .unwrap()
            .write_all(&file)
            .unwrap();
    }
    let temp = TempDir::new().unwrap();
    let reply = upload(
        router(&pool, temp.path()).await,
        pdf_part(&file),
        StatusCode::ACCEPTED,
    )
    .await;
    let id = reply["document_id"].as_str().unwrap();
    assert_eq!(
        fs::read(temp.path().join(format!("{id}.pdf"))).unwrap(),
        file
    );
    assert_counts(&pool, 1).await;
}

#[sqlx::test]
async fn accepts_xref_stream_with_compact_dictionary(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let file = xref_stream_pdf("/Type/XRef");

    let reply = upload(
        router(&pool, temp.path()).await,
        part(
            "file",
            "r\u{e9}sum\u{e9}.pdf",
            Some("application/pdf"),
            &file,
        ),
        StatusCode::ACCEPTED,
    )
    .await;

    let id = reply["document_id"].as_str().unwrap();
    assert_eq!(
        fs::read(temp.path().join(format!("{id}.pdf"))).unwrap(),
        file
    );
    assert_counts(&pool, 1).await;
}

#[sqlx::test]
async fn pdf_typed_field_without_filename_never_writes(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let mut body = format!(
        "--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"file\"\r\nContent-Type: application/pdf\r\n\r\n"
    )
    .into_bytes();
    body.extend_from_slice(&sample_pdf(None));
    body.extend_from_slice(b"\r\n");

    let result = upload(
        router(&pool, temp.path()).await,
        body,
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;

    assert_eq!(result["error"]["code"], "bad_request");
    assert_counts(&pool, 0).await;
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);
}

#[sqlx::test]
async fn attachment_disposition_never_writes(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let mut body = format!(
        "--{BOUNDARY}\r\nContent-Disposition: attachment; name=\"file\"; filename=\"sample.pdf\"\r\nContent-Type: application/pdf\r\n\r\n"
    )
    .into_bytes();
    body.extend_from_slice(&sample_pdf(None));
    body.extend_from_slice(b"\r\n");

    let result = upload(
        router(&pool, temp.path()).await,
        body,
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;

    assert_eq!(result["error"]["code"], "bad_request");
    assert_counts(&pool, 0).await;
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);
}

#[sqlx::test]
async fn last_content_disposition_controls_multipart_validation(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let file = sample_pdf(None);
    let body = |first, last| {
        let mut body = format!(
            "--{BOUNDARY}\r\nContent-Disposition: {first}; name=\"file\"; filename=\"sample.pdf\"\r\nContent-Disposition: {last}; name=\"file\"; filename=\"sample.pdf\"\r\nContent-Type: application/pdf\r\n\r\n"
        )
        .into_bytes();
        body.extend_from_slice(&file);
        body.extend_from_slice(b"\r\n");
        body
    };

    let result = upload(
        router(&pool, temp.path()).await,
        body("form-data", "attachment"),
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;
    assert_eq!(result["error"]["code"], "bad_request");
    assert_counts(&pool, 0).await;
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);

    let reply = upload(
        router(&pool, temp.path()).await,
        body("attachment", "form-data"),
        StatusCode::ACCEPTED,
    )
    .await;
    let id = reply["document_id"].as_str().unwrap();
    assert_eq!(
        fs::read(temp.path().join(format!("{id}.pdf"))).unwrap(),
        file
    );
    assert_counts(&pool, 1).await;
}

#[sqlx::test]
async fn enforces_file_limit_separately_from_multipart_overhead(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let api = router(&pool, temp.path()).await;
    for len in [LIMIT + 1, LIMIT + 16 * 1024 + 1] {
        let result = upload(
            api.clone(),
            pdf_part(&sample_pdf(Some(len))),
            StatusCode::PAYLOAD_TOO_LARGE,
        )
        .await;
        assert_eq!(result["error"]["code"], "upload_too_large");
    }
    assert_counts(&pool, 0).await;
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);
    let reply = upload(
        api,
        part(
            "file",
            "name.txt",
            Some("application/pdf"),
            &sample_pdf(Some(LIMIT)),
        ),
        StatusCode::ACCEPTED,
    )
    .await;
    let id = reply["document_id"].as_str().unwrap();
    assert_eq!(
        fs::metadata(temp.path().join(format!("{id}.pdf")))
            .unwrap()
            .len(),
        LIMIT as u64
    );
    assert_counts(&pool, 1).await;
}

#[sqlx::test]
async fn document_insert_failure_rolls_back_job_without_a_file(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    sqlx::query("ALTER TABLE documents ADD CONSTRAINT reject_pdf CHECK (source <> 'pdf')")
        .execute(&pool)
        .await
        .unwrap();
    let reply = upload(
        router(&pool, temp.path()).await,
        pdf_part(&sample_pdf(None)),
        StatusCode::INTERNAL_SERVER_ERROR,
    )
    .await;
    assert_eq!(
        reply,
        json!({"error":{"code":"internal_error","message":"An internal error occurred."}})
    );
    assert_counts(&pool, 0).await;
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);
}

#[sqlx::test]
async fn filesystem_failure_rolls_back_job_and_document(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let blocked_directory = temp.path().join("uploads");
    fs::write(&blocked_directory, "leave intact").unwrap();
    let reply = upload(
        router(&pool, &blocked_directory).await,
        pdf_part(&sample_pdf(None)),
        StatusCode::INTERNAL_SERVER_ERROR,
    )
    .await;
    assert_eq!(reply["error"]["code"], "internal_error");
    assert!(
        backend::audit::list(&pool, 1, 20)
            .await
            .unwrap()
            .items
            .is_empty()
    );
    assert_counts(&pool, 0).await;
    assert_eq!(
        fs::read_to_string(&blocked_directory).unwrap(),
        "leave intact"
    );
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 1);
}

#[sqlx::test(migrations = false)]
async fn migration_upgrades_existing_pubmed_rows_without_changing_job_defaults(pool: MySqlPool) {
    sqlx::migrate!().run_to(1, &pool).await.unwrap();
    let job = "INSERT INTO ingest_jobs (kind, params) VALUES ('pubmed', '{\"pmids\":[\"123\"]}')";
    let job_id = sqlx::query(job)
        .execute(&pool)
        .await
        .unwrap()
        .last_insert_id();
    let article = db::documents::insert_pending_pubmed(
        &pool,
        &db::documents::NewPubmedDocument {
            ingest_job_id: Some(job_id),
            pmid: "123".into(),
            title: "Example article".into(),
            journal: None,
            year: None,
            authors: vec![],
            mesh_terms: vec![],
        },
    )
    .await
    .unwrap();
    db::documents::mark_indexed(&pool, article).await.unwrap();
    db::migrate(&pool).await.unwrap();
    sqlx::query(job).execute(&pool).await.unwrap();
    let statuses: Vec<String> =
        sqlx::query_scalar("SELECT CAST(status AS CHAR) FROM ingest_jobs ORDER BY id")
            .fetch_all(&pool)
            .await
            .unwrap();
    assert_eq!(statuses, ["running", "running"]);
    assert_eq!(db::interrupt_running(&pool).await.unwrap(), 2);
    let document = db::documents::find_by_pmid(&pool, "123")
        .await
        .unwrap()
        .unwrap();
    assert_eq!(document.id, article);
    assert_eq!(document.status, db::documents::DocumentStatus::Indexed);
    assert!(find_summary(&pool, article).await.unwrap().is_none());
    assert!(matches!(
        save_summary(
            &pool,
            &PdfSummary {
                document_id: article,
                document_summary: "Not applicable".into(),
                section_summaries: Vec::new()
            }
        )
        .await,
        Err(sqlx::Error::RowNotFound)
    ));
}

#[sqlx::test]
async fn summaries_preserve_order_and_replace_atomically_on_retry(pool: MySqlPool) {
    let temp = TempDir::new().unwrap();
    let reply = upload(
        router(&pool, temp.path()).await,
        pdf_part(&sample_pdf(None)),
        StatusCode::ACCEPTED,
    )
    .await;
    let document_id = serde_json::from_value(reply["document_id"].clone()).unwrap();
    assert!(find_summary(&pool, document_id).await.unwrap().is_none());
    let section = |summary: &str| SectionSummary {
        title: "Results".into(),
        summary: summary.into(),
    };
    let mut summary = PdfSummary {
        document_id,
        document_summary: "Example summary".into(),
        section_summaries: vec![section("Z first"), section("A second")],
    };
    save_summary(&pool, &summary).await.unwrap();
    save_summary(&pool, &summary).await.unwrap();
    assert_eq!(
        find_summary(&pool, document_id).await.unwrap().unwrap(),
        summary
    );
    sqlx::query("ALTER TABLE section_summaries ADD CONSTRAINT reject_replacement CHECK (summary <> 'Replacement')")
    .execute(&pool)
    .await
    .unwrap();
    let replacement = PdfSummary {
        document_id,
        document_summary: "Replacement".into(),
        section_summaries: vec![section("Replacement")],
    };
    assert!(save_summary(&pool, &replacement).await.is_err());
    assert_eq!(
        find_summary(&pool, document_id).await.unwrap().unwrap(),
        summary
    );
    sqlx::query("ALTER TABLE section_summaries DROP CHECK reject_replacement")
        .execute(&pool)
        .await
        .unwrap();
    save_summary(&pool, &replacement).await.unwrap();
    assert_eq!(
        find_summary(&pool, document_id).await.unwrap().unwrap(),
        replacement
    );
    summary.section_summaries.clear();
    save_summary(&pool, &summary).await.unwrap();
    assert_eq!(
        find_summary(&pool, document_id).await.unwrap().unwrap(),
        summary
    );
}

mod ingest {
    use super::*;
    use backend::{AppState, pdf_ingest::run_worker};
    use std::time::Duration;
    use tokio::task::JoinHandle;
    use wiremock::{
        Mock, MockServer, ResponseTemplate,
        matchers::{body_json, method, path},
    };

    const ORIGINAL: &str = "Example";

    struct Demo {
        state: AppState,
        api: Router,
        ai: MockServer,
        root: TempDir,
        file: Vec<u8>,
    }

    impl Demo {
        async fn new(pool: MySqlPool) -> Self {
            let ai = MockServer::start().await;
            let root = TempDir::new().unwrap();
            let state = common::state(pool.clone(), &root.path().join("dist"), &ai.uri());
            let api = common::signed_in(
                app_with_uploads(state.clone(), root.path().join("uploads")),
                &pool,
                Role::User,
            )
            .await;
            let (pdf, offsets) = pdf_objects(
                "1.4",
                &[
                    CATALOG,
                    "<< /Type /Pages /Count 2 /Kids [3 0 R 4 0 R] >>",
                    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>",
                    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 5 0 R /Resources << /Font << /F1 6 0 R >> >> >>",
                    CONTENTS,
                    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                ],
            );
            Self {
                state,
                api,
                ai,
                root,
                file: classic_xref(pdf, offsets, None),
            }
        }

        fn run(&self) -> Worker {
            Worker(tokio::spawn(run_worker(self.state.clone())))
        }

        async fn queue(&self) -> (u64, Uuid) {
            let accepted =
                upload(self.api.clone(), pdf_part(&self.file), StatusCode::ACCEPTED).await;
            (
                accepted["job_id"].as_u64().unwrap(),
                serde_json::from_value(accepted["document_id"].clone()).unwrap(),
            )
        }

        async fn call(api: &Router, method: &str, endpoint: String, expected: StatusCode) -> Value {
            let req = Request::builder()
                .method(method)
                .uri(endpoint)
                .body(Body::empty())
                .unwrap();
            let res = api.clone().oneshot(req).await.unwrap();
            assert_eq!(res.status(), expected);
            serde_json::from_slice(&to_bytes(res.into_body(), 4096).await.unwrap()).unwrap()
        }

        async fn status(&self, id: u64) -> Value {
            Self::call(
                &self.api,
                "GET",
                format!("/api/imports/{id}"),
                StatusCode::OK,
            )
            .await
        }

        async fn completed(&self, id: u64) -> Value {
            Self::wait_for_completion(&self.api, id).await
        }

        async fn wait_for_completion(api: &Router, id: u64) -> Value {
            tokio::time::timeout(Duration::from_secs(8), async {
                loop {
                    let job =
                        Self::call(api, "GET", format!("/api/imports/{id}"), StatusCode::OK).await;
                    match job["status"].as_str().unwrap() {
                        "completed" => return job,
                        "queued" | "running" => tokio::time::sleep(Duration::from_millis(25)).await,
                        other => panic!("unexpected job status: {other}"),
                    }
                }
            })
            .await
            .expect("job did not finish")
        }

        async fn retry(&self, id: u64, expected: StatusCode) -> Value {
            Self::call(
                &self.api,
                "POST",
                format!("/api/imports/{id}/retry"),
                expected,
            )
            .await
        }

        async fn summary(&self, id: Uuid, expected: StatusCode) -> Value {
            Self::call(
                &self.api,
                "GET",
                format!("/api/documents/{id}/summary"),
                expected,
            )
            .await
        }

        async fn mock_extract(&self, response: ResponseTemplate) {
            let file = self.file.clone();
            Mock::given(method("POST"))
                .and(path("/pdf/extract"))
                .and(move |request: &wiremock::Request| {
                    let Some(content_type) = request.headers.get("content-type") else { return false };
                    let Ok(value) = content_type.to_str() else { return false };
                    let Some(boundary) = value.strip_prefix("multipart/form-data; boundary=") else { return false };
                    let prefix = format!("--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"document.pdf\"\r\nContent-Type: application/pdf\r\n\r\n");
                    let suffix = format!("\r\n--{boundary}--\r\n");
                    request.body.strip_prefix(prefix.as_bytes())
                        .and_then(|bytes| bytes.strip_suffix(suffix.as_bytes())) == Some(file.as_slice())
                })
                .respond_with(response).expect(1).mount(&self.ai).await;
        }

        async fn mock_index(&self, id: Uuid, result: Value) {
            Mock::given(method("POST"))
                .and(path("/index"))
                .and(body_json(json!({"documents":[{"document_id":id,"pages":[
                    {"page":1,"section":null,"text":""}, {"page":2,"section":null,"text":ORIGINAL}
                ]}]})))
                .respond_with(ok(json!({"results":[result]})))
                .expect(1)
                .mount(&self.ai)
                .await;
        }

        async fn mock_summary(&self, id: Uuid, respond: impl wiremock::Respond + 'static) {
            Mock::given(method("POST"))
                .and(path("/summarize"))
                .and(body_json(
                    json!({"document_id":id,"sections":[{"title":"Page 2","text":ORIGINAL}]}),
                ))
                .respond_with(respond)
                .expect(1)
                .mount(&self.ai)
                .await;
        }
    }

    struct Worker(JoinHandle<()>);

    impl Drop for Worker {
        fn drop(&mut self) {
            self.0.abort();
        }
    }

    fn ok(body: Value) -> ResponseTemplate {
        ResponseTemplate::new(200).set_body_json(body)
    }

    fn extraction() -> ResponseTemplate {
        ok(
            json!({"page_count":2,"pages":[{"page":1,"text":""},{"page":2,"text":ORIGINAL}],"sections":[]}),
        )
    }

    fn indexed(document_id: Uuid) -> Value {
        json!({"document_id":document_id,"status":"indexed","chunk_count":1})
    }

    fn summaries() -> Value {
        json!({"document_summary":"Generated document summary", "section_summaries":[{"title":"Page 2","summary":"Generated page summary"}]})
    }

    #[sqlx::test]
    async fn index_and_summary_failures_retry_same_document_then_publish_summary(pool: MySqlPool) {
        let demo = Demo::new(pool.clone()).await;
        let (job, id) = demo.queue().await;
        let queued = demo.status(job).await;
        assert_eq!(
            queued,
            json!({"id":job,"kind":"pdf","status":"queued","total":1,"indexed":0,"failed":0,"skipped":0,
            "started_at":queued["started_at"],"finished_at":null,"document_id":id,"document_status":"pending","retryable":false,"error":null})
        );
        assert!(queued["started_at"].is_string());
        assert_eq!(
            demo.retry(job, StatusCode::CONFLICT).await["error"]["code"],
            "job_running"
        );
        demo.mock_extract(extraction()).await;
        demo.mock_index(
            id,
            json!({"document_id":id,"status":"failed","error":"private upstream index detail"}),
        )
        .await;
        let _worker = demo.run();
        let failed = demo.completed(job).await;
        assert_eq!(failed["failed"], 1);
        assert_eq!(failed["document_status"], "failed");
        assert_eq!(failed["retryable"], true);
        assert_eq!(failed["error"]["code"], "ai_failure");
        assert!(!failed.to_string().contains("private upstream"));
        assert_eq!(demo.ai.received_requests().await.unwrap().len(), 2);
        demo.ai.verify().await;
        demo.ai.reset().await;

        demo.mock_extract(extraction()).await;
        demo.mock_index(id, indexed(id)).await;
        demo.mock_summary(
            id,
            ResponseTemplate::new(503)
                .set_body_json(json!({"detail":"private upstream Ollama detail"})),
        )
        .await;
        assert_eq!(
            demo.retry(job, StatusCode::ACCEPTED).await,
            json!({"job_id":job,"document_id":id})
        );
        let failed = demo.completed(job).await;
        assert_eq!(failed["indexed"], 0);
        assert_eq!(failed["failed"], 1);
        assert_eq!(failed["retryable"], true);
        assert!(!failed.to_string().contains("private upstream"));
        demo.summary(id, StatusCode::NOT_FOUND).await;
        demo.ai.verify().await;
        demo.ai.reset().await;

        demo.mock_extract(extraction()).await;
        demo.mock_index(id, indexed(id)).await;
        demo.mock_summary(id, ok(summaries())).await;
        assert_eq!(
            demo.retry(job, StatusCode::ACCEPTED).await,
            json!({"job_id":job,"document_id":id})
        );
        let done = demo.completed(job).await;
        assert_eq!(
            done,
            json!({"id":job,"kind":"pdf","status":"completed","total":1,"indexed":1,"failed":0,"skipped":0,
            "started_at":done["started_at"],"finished_at":done["finished_at"],"document_id":id,"document_status":"indexed","retryable":false,"error":null})
        );
        assert!(done["finished_at"].is_string());
        assert_eq!(
            demo.retry(job, StatusCode::CONFLICT).await["error"]["code"],
            "job_not_retryable"
        );
        let mut expected = summaries();
        expected["document_id"] = json!(id);
        assert_eq!(demo.summary(id, StatusCode::OK).await, expected);
        let persisted: (Option<u32>, i64) = sqlx::query_as(
            "SELECT page_count,
            (SELECT COUNT(*) FROM section_summaries WHERE document_id = documents.id)
            FROM documents WHERE id = ?",
        )
        .bind(id)
        .fetch_one(&pool)
        .await
        .unwrap();
        assert_eq!(persisted, (Some(2), 1));
        assert_counts(&pool, 1).await;
    }

    #[sqlx::test]
    async fn unreadable_and_missing_files_require_replacement(pool: MySqlPool) {
        let demo = Demo::new(pool).await;
        let (unreadable, _) = demo.queue().await;
        let (missing, id) = demo.queue().await;
        fs::remove_file(demo.root.path().join("uploads").join(format!("{id}.pdf"))).unwrap();
        demo.mock_extract(
            ResponseTemplate::new(422).set_body_json(json!({"detail":"secret file path"})),
        )
        .await;
        let _worker = demo.run();
        for (id, error) in [
            (
                unreadable,
                json!({"code":"pdf_unreadable","message":"Upload a readable PDF with selectable text. OCR is not supported."}),
            ),
            (
                missing,
                json!({"code":"pdf_file_missing","message":"The saved PDF is missing. Upload the PDF again."}),
            ),
        ] {
            let done = demo.completed(id).await;
            assert_eq!(done["failed"], 1);
            assert_eq!(done["document_status"], "failed");
            assert_eq!(done["retryable"], false);
            assert_eq!(done["error"], error);
            assert_eq!(
                demo.retry(id, StatusCode::CONFLICT).await["error"]["code"],
                "job_not_retryable"
            );
        }
        assert_eq!(demo.ai.received_requests().await.unwrap().len(), 1);
        Demo::call(
            &demo.api,
            "GET",
            "/api/imports/9999".into(),
            StatusCode::NOT_FOUND,
        )
        .await;
        demo.retry(9999, StatusCode::NOT_FOUND).await;
    }

    #[sqlx::test]
    async fn restart_interrupts_running_but_claims_queued_and_pubmed_finishes_independently(
        pool: MySqlPool,
    ) {
        let demo = Demo::new(pool.clone()).await;
        let (pdf, pdf_id) = demo.queue().await;
        let (queued, queued_id) = demo.queue().await;
        demo.mock_extract(extraction()).await;
        demo.mock_index(pdf_id, indexed(pdf_id)).await;
        let (entered, mut summarizing) = tokio::sync::mpsc::unbounded_channel();
        demo.mock_summary(pdf_id, move |_: &wiremock::Request| {
            entered.send(()).unwrap();
            ok(summaries()).set_delay(Duration::from_secs(20))
        })
        .await;
        let mut worker = demo.run();
        tokio::time::timeout(Duration::from_secs(8), summarizing.recv())
            .await
            .unwrap()
            .unwrap();
        let running = demo.status(pdf).await;
        assert_eq!(running["status"], "running");
        assert_eq!(running["retryable"], false);
        assert_eq!(
            demo.retry(pdf, StatusCode::CONFLICT).await["error"]["code"],
            "job_running"
        );
        demo.summary(pdf_id, StatusCode::NOT_FOUND).await;

        Mock::given(path("/pubmed/resolve"))
            .and(body_json(json!({"pmids":["42"]})))
            .respond_with(ok(json!({"pmids":["42"]})))
            .expect(1)
            .mount(&demo.ai)
            .await;
        Mock::given(path("/pubmed/fetch")).and(body_json(json!({"pmids":["42"]})))
            .respond_with(ok(json!({"documents":[{"pmid":"42","title":"Literature","abstract":"Abstract evidence","authors":[],"mesh_terms":[]}],"missing":[]})))
            .expect(1).mount(&demo.ai).await;
        Mock::given(path("/index")).and(|request: &wiremock::Request| {
            request.body_json::<Value>().unwrap()["documents"][0]["pages"]
                == json!([{"page":null,"section":"Abstract","text":"Literature\n\nAbstract evidence"}])
        }).respond_with(|request: &wiremock::Request| {
            let value: Value = request.body_json().unwrap();
            let id = serde_json::from_value(value["documents"][0]["document_id"].clone()).unwrap();
            ok(json!({"results":[indexed(id)]}))
        }).expect(1).mount(&demo.ai).await;
        let req = Request::post("/api/imports/pubmed")
            .header("content-type", "application/json")
            .body(Body::from(r#"{"pmids":["42"]}"#))
            .unwrap();
        let admin = common::signed_in(
            app_with_uploads(demo.state.clone(), demo.root.path().join("uploads")),
            &demo.state.pool,
            Role::Admin,
        )
        .await;
        let response = admin.clone().oneshot(req).await.unwrap();
        assert_eq!(response.status(), StatusCode::ACCEPTED);
        let accepted: Value =
            serde_json::from_slice(&to_bytes(response.into_body(), 4096).await.unwrap()).unwrap();
        let pubmed = accepted["job_id"].as_u64().unwrap();
        assert_eq!(accepted, json!({"job_id":pubmed}));
        let done = Demo::wait_for_completion(&admin, pubmed).await;
        assert_eq!(
            done,
            json!({"id":pubmed,"kind":"pubmed","status":"completed","total":1,"indexed":1,"failed":0,"skipped":0,
            "started_at":done["started_at"],"finished_at":done["finished_at"]})
        );
        let abstract_id = db::documents::find_by_pmid(&pool, "42")
            .await
            .unwrap()
            .unwrap()
            .id;
        demo.summary(abstract_id, StatusCode::NOT_FOUND).await;
        assert_eq!(demo.status(pdf).await["status"], "running");
        assert_eq!(demo.ai.received_requests().await.unwrap().len(), 6);
        demo.ai.verify().await;

        worker.0.abort();
        assert!((&mut worker.0).await.unwrap_err().is_cancelled());
        assert_eq!(db::interrupt_running(&pool).await.unwrap(), 1);
        let interrupted = demo.status(pdf).await;
        assert_eq!(interrupted["status"], "interrupted");
        assert_eq!(interrupted["retryable"], true);
        assert_eq!(interrupted["error"]["code"], "job_interrupted");
        let saved = demo
            .root
            .path()
            .join("uploads")
            .join(format!("{pdf_id}.pdf"));
        fs::remove_file(&saved).unwrap();
        let missing = demo.status(pdf).await;
        assert_eq!(missing["retryable"], false);
        assert_eq!(missing["error"]["code"], "pdf_file_missing");
        assert_eq!(
            demo.retry(pdf, StatusCode::CONFLICT).await["error"]["code"],
            "job_not_retryable"
        );
        fs::write(saved, &demo.file).unwrap();
        assert_eq!(demo.status(queued).await["status"], "queued");
        demo.ai.reset().await;

        demo.mock_extract(extraction()).await;
        demo.mock_index(queued_id, indexed(queued_id)).await;
        demo.mock_summary(queued_id, ok(summaries())).await;
        let _restarted = demo.run();
        assert_eq!(demo.completed(queued).await["indexed"], 1);
        demo.ai.verify().await;
        demo.ai.reset().await;

        demo.mock_extract(extraction()).await;
        demo.mock_index(pdf_id, indexed(pdf_id)).await;
        demo.mock_summary(pdf_id, ok(summaries())).await;
        assert_eq!(
            demo.retry(pdf, StatusCode::ACCEPTED).await,
            json!({"job_id":pdf,"document_id":pdf_id})
        );
        assert_eq!(demo.completed(pdf).await["indexed"], 1);
        demo.summary(pdf_id, StatusCode::OK).await;
        assert_eq!(
            Demo::call(
                &admin,
                "GET",
                format!("/api/imports/{pubmed}"),
                StatusCode::OK
            )
            .await,
            done
        );
    }
}
