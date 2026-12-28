use std::{fmt::Write as _, fs, io::Write, path::Path};

use axum::{
    Router,
    body::{Body, to_bytes},
    http::{Request, StatusCode, header},
};
use backend::{
    db::{
        self,
        pdf::{PdfSummary, SectionSummary, find_summary, save_summary},
    },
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

fn router(pool: &MySqlPool, directory: &Path) -> Router {
    Router::new().nest(
        "/api",
        pdf_upload::router(pool.clone(), directory.to_owned()),
    )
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
        router(&pool, &directory),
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
            router(&pool, temp.path()),
            body,
            StatusCode::UNPROCESSABLE_ENTITY,
        )
        .await;
        assert_eq!(result["error"]["code"], "bad_request");
    }
    send(
        router(&pool, temp.path()),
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
            router(&pool, temp.path()),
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
            router(&pool, temp.path()),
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
        router(&pool, temp.path()),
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
            router(&pool, temp.path()),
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
            router(&pool, &directory),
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
        router(&pool, &directory),
        pdf_part(&pdf_with_page_tree(&objects)),
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;
    objects[2] = "<< /Type /Pages /Parent 2 0 R /Count 2 /Kids [4 0 R 5 0 R] >>";
    let blank = objects[3];
    objects[3] = "<< /Type /Page /Parent 2 0 R >>";
    upload(
        router(&pool, &directory),
        pdf_part(&pdf_with_page_tree(&objects)),
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;
    assert_counts(&pool, 0).await;
    assert!(!directory.exists());

    objects[3] = blank;
    let file = pdf_with_page_tree(&objects);
    let reply = upload(
        router(&pool, &directory),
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
            router(&pool, &directory),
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
        router(&pool, &directory),
        part("file", ".pdf", None, b"not a PDF"),
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;
    assert_counts(&pool, 0).await;
    assert!(!directory.exists());

    let file = sample_pdf(None);
    for name in [".pdf", ".PdF"] {
        let reply = upload(
            router(&pool, &directory),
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
        router(&pool, temp.path()),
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
        router(&pool, temp.path()),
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
        router(&pool, temp.path()),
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
        router(&pool, temp.path()),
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
        router(&pool, temp.path()),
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
        router(&pool, temp.path()),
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
        router(&pool, temp.path()),
        body("form-data", "attachment"),
        StatusCode::UNPROCESSABLE_ENTITY,
    )
    .await;
    assert_eq!(result["error"]["code"], "bad_request");
    assert_counts(&pool, 0).await;
    assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);

    let reply = upload(
        router(&pool, temp.path()),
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
    let api = router(&pool, temp.path());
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
        router(&pool, temp.path()),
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
        router(&pool, &blocked_directory),
        pdf_part(&sample_pdf(None)),
        StatusCode::INTERNAL_SERVER_ERROR,
    )
    .await;
    assert_eq!(reply["error"]["code"], "internal_error");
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
        router(&pool, temp.path()),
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
