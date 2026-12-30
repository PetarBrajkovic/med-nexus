use std::{io, time::Duration};

use axum::{
    Json,
    extract::{Path, State, rejection::PathRejection},
    http::StatusCode,
};
use serde::Serialize;
use uuid::Uuid;

use crate::{
    AppState,
    auth::SignedIn,
    db::{
        jobs,
        pdf::{self, PdfJob, PdfSummary, SectionSummary},
    },
    error::AppError,
    pdf_upload::Accepted,
    python::{
        IndexDocument, IndexPage, IndexRequest, IndexResult, PdfExtraction, PdfSection,
        PythonClient, PythonError, SummaryRequest, SummarySection,
    },
};

#[derive(Clone, Copy, Serialize)]
struct Failure {
    code: &'static str,
    message: &'static str,
    #[serde(skip)]
    retryable: bool,
}

const UNREADABLE: Failure = Failure {
    code: "pdf_unreadable",
    message: "Upload a readable PDF with selectable text. OCR is not supported.",
    retryable: false,
};
const MISSING: Failure = Failure {
    code: "pdf_file_missing",
    message: "The saved PDF is missing. Upload the PDF again.",
    retryable: false,
};
const STORAGE: Failure = Failure {
    code: "pdf_file_unavailable",
    message: "The saved PDF could not be read.",
    retryable: true,
};
const INTERRUPTED: Failure = Failure {
    code: "job_interrupted",
    message: "PDF processing was interrupted.",
    retryable: true,
};
const TIMEOUT: Failure = Failure {
    code: "ai_timeout",
    message: "The AI service took too long to respond.",
    retryable: true,
};
const UNAVAILABLE: Failure = Failure {
    code: "ai_unavailable",
    message: "The AI service is not responding.",
    retryable: true,
};
const INVALID: Failure = Failure {
    code: "ai_invalid_response",
    message: "The AI service did not return a valid response.",
    retryable: true,
};
const AI_FAILURE: Failure = Failure {
    code: "ai_failure",
    message: "The AI service could not complete PDF processing.",
    retryable: true,
};

fn ai_failure(error: PythonError) -> Failure {
    match error {
        PythonError::Timeout(_) => TIMEOUT,
        PythonError::Unavailable(_) => UNAVAILABLE,
        PythonError::Http { .. } => AI_FAILURE,
        _ => INVALID,
    }
}

fn job_failure(job: &PdfJob) -> Option<Failure> {
    if job.job.status == "interrupted" {
        return Some(INTERRUPTED);
    }
    if job.document_status != "failed" {
        return None;
    }
    let code = job.error.as_deref();
    Some(
        [
            UNREADABLE,
            MISSING,
            STORAGE,
            TIMEOUT,
            UNAVAILABLE,
            INVALID,
            AI_FAILURE,
        ]
        .into_iter()
        .find(|failure| Some(failure.code) == code)
        .unwrap_or(AI_FAILURE),
    )
}

async fn file_present(job: &PdfJob) -> Result<bool, io::Error> {
    let Some(path) = &job.file_path else {
        return Ok(false);
    };
    match tokio::fs::metadata(path).await {
        Ok(metadata) => Ok(metadata.is_file()),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error),
    }
}

#[derive(Serialize)]
pub(crate) struct PdfStatus {
    #[serde(flatten)]
    job: jobs::Job,
    document_id: Uuid,
    document_status: String,
    retryable: bool,
    error: Option<Failure>,
}

pub(crate) async fn status(state: &AppState, id: u64) -> Result<Option<PdfStatus>, AppError> {
    let job = {
        let mut conn = state.pool.acquire().await?;
        pdf::find_job(&mut conn, id, false).await?
    };
    let Some(job) = job else { return Ok(None) };
    let mut error = job_failure(&job);
    let mut retryable = false;
    if !job.deleting && error.is_some_and(|failure| failure.retryable) {
        match file_present(&job).await {
            Ok(true) => retryable = true,
            Ok(false) => error = Some(MISSING),
            Err(_) => error = Some(STORAGE),
        }
    }
    Ok(Some(PdfStatus {
        job: job.job,
        document_id: job.document_id,
        document_status: job.document_status,
        retryable,
        error,
    }))
}

pub(crate) async fn retry(state: &AppState, id: u64) -> Result<Option<Accepted>, AppError> {
    let mut tx = state.pool.begin().await?;
    let Some(job) = pdf::find_job(&mut tx, id, true).await? else {
        return Ok(None);
    };
    if job.deleting {
        return Ok(None);
    }
    if matches!(job.job.status.as_str(), "queued" | "running") {
        return Err(AppError::JobRunning);
    }
    if !job_failure(&job).is_some_and(|failure| failure.retryable)
        || !file_present(&job).await.unwrap_or(false)
    {
        return Err(AppError::JobNotRetryable);
    }
    pdf::requeue(&mut tx, &job).await?;
    tx.commit().await?;
    Ok(Some(Accepted {
        job_id: id,
        document_id: job.document_id,
    }))
}

pub(crate) async fn summary(
    SignedIn(_): SignedIn,
    State(state): State<AppState>,
    path: Result<Path<Uuid>, PathRejection>,
) -> Result<Json<PdfSummary>, AppError> {
    let Path(id) = path.map_err(|error| AppError::BadRequest(error.to_string()))?;
    pdf::find_summary(&state.pool, id)
        .await?
        .map(Json)
        .ok_or(AppError::NotFound)
}

pub async fn run_worker(state: AppState) {
    while !state.pool.is_closed() {
        match pdf::claim(&state.pool).await {
            Ok(Some(job)) => {
                let result = ingest(&state.python, &job).await.map_err(|failure| {
                    tracing::warn!(
                        job_id = job.job.id,
                        code = failure.code,
                        "PDF processing failed"
                    );
                    failure.code
                });
                if let Err(error) = pdf::complete(&state.pool, &job, result).await {
                    tracing::error!(job_id = job.job.id, %error, "could not complete PDF job");
                    while !state.pool.is_closed() {
                        if jobs::finish(&state.pool, job.job.id, "interrupted")
                            .await
                            .is_ok()
                        {
                            break;
                        }
                        tokio::time::sleep(Duration::from_secs(1)).await;
                    }
                }
            }
            Ok(None) => tokio::time::sleep(Duration::from_millis(250)).await,
            Err(error) => {
                tracing::warn!(%error, "could not claim PDF job");
                tokio::time::sleep(Duration::from_secs(1)).await;
            }
        }
    }
}

async fn ingest(python: &PythonClient, job: &PdfJob) -> Result<(u32, PdfSummary), Failure> {
    let path = job.file_path.as_ref().ok_or(MISSING)?;
    let bytes = tokio::fs::read(path).await.map_err(|error| {
        if error.kind() == io::ErrorKind::NotFound {
            MISSING
        } else {
            STORAGE
        }
    })?;
    let extraction = python
        .extract_pdf(bytes)
        .await
        .map_err(|error| match error {
            PythonError::Http {
                status: StatusCode::UNPROCESSABLE_ENTITY,
                ..
            } => UNREADABLE,
            _ => ai_failure(error),
        })?;
    if extraction.page_count as usize != extraction.pages.len()
        || extraction
            .pages
            .iter()
            .enumerate()
            .any(|(index, page)| page.page as usize != index + 1)
    {
        return Err(INVALID);
    }
    if extraction
        .pages
        .iter()
        .all(|page| page.text.trim().is_empty())
    {
        return Err(UNREADABLE);
    }

    let document_id = job.document_id;
    let sections = reliable_sections(&extraction);
    let request = IndexRequest {
        documents: vec![IndexDocument {
            document_id,
            pages: index_pages(&extraction, sections),
        }],
    };
    let response = python.index(&request).await.map_err(ai_failure)?;
    match response.results.as_slice() {
        [
            IndexResult::Indexed {
                document_id: id,
                chunk_count,
            },
        ] if *id == document_id && *chunk_count > 0 => (),
        [
            IndexResult::Failed {
                document_id: id, ..
            },
        ] if *id == document_id => return Err(AI_FAILURE),
        _ => return Err(INVALID),
    }

    let request = SummaryRequest {
        document_id,
        sections: summary_sections(&extraction, sections),
    };
    let response = python.summarize(&request).await.map_err(ai_failure)?;
    if response.document_summary.trim().is_empty()
        || response.section_summaries.len() != request.sections.len()
        || response
            .section_summaries
            .iter()
            .zip(&request.sections)
            .any(|(result, input)| result.title != input.title || result.summary.trim().is_empty())
    {
        return Err(INVALID);
    }
    Ok((
        extraction.page_count,
        PdfSummary {
            document_id,
            document_summary: response.document_summary,
            section_summaries: response
                .section_summaries
                .into_iter()
                .map(|section| SectionSummary {
                    title: section.title,
                    summary: section.summary,
                })
                .collect(),
        },
    ))
}

fn reliable_sections(extraction: &PdfExtraction) -> &[PdfSection] {
    let sections = &extraction.sections;
    if sections.iter().any(|section| {
        section.start_page == 0
            || section.start_page > extraction.page_count
            || section.title.trim().is_empty()
            || section.text.trim().is_empty()
    }) || sections
        .windows(2)
        .any(|pair| pair[0].start_page > pair[1].start_page)
    {
        &[]
    } else {
        sections
    }
}

fn index_pages(extraction: &PdfExtraction, mut sections: &[PdfSection]) -> Vec<IndexPage> {
    let mut active = None;
    extraction
        .pages
        .iter()
        .map(|page| {
            let starts = sections.partition_point(|section| section.start_page == page.page);
            let label = match starts {
                0 => active,
                1 if sections[0]
                    .text
                    .strip_prefix(page.text.trim_end())
                    .is_some_and(|remaining| {
                        remaining.is_empty() || remaining.starts_with('\n')
                    }) =>
                {
                    Some(&sections[0].title)
                }
                _ => None,
            };
            if starts > 0 {
                active = Some(&sections[starts - 1].title);
                sections = &sections[starts..];
            }
            IndexPage {
                page: Some(page.page),
                section: label.cloned(),
                text: page.text.clone(),
            }
        })
        .collect()
}

fn summary_sections<'a>(
    extraction: &'a PdfExtraction,
    sections: &'a [PdfSection],
) -> Vec<SummarySection<'a>> {
    fn lines(text: &str) -> impl Iterator<Item = &str> {
        text.lines().map(str::trim).filter(|line| !line.is_empty())
    }
    let original = extraction.pages.iter().flat_map(|page| lines(&page.text));
    let section_text = sections.iter().flat_map(|section| lines(&section.text));
    if !sections.is_empty() && original.eq(section_text) {
        sections
            .iter()
            .map(|section| SummarySection {
                title: section.title.clone(),
                text: &section.text,
            })
            .collect()
    } else {
        extraction
            .pages
            .iter()
            .filter(|page| !page.text.trim().is_empty())
            .map(|page| SummarySection {
                title: format!("Page {}", page.page),
                text: &page.text,
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn labels_only_pages_reliably_inside_one_section_without_changing_text() {
        let extraction = serde_json::from_value(serde_json::json!({
            "page_count":5,
            "pages":[
                {"page":1,"text":"Cover"},
                {"page":2,"text":"Introduction\nOriginal"},
                {"page":3,"text":"Remaining introduction\nMethods\nOriginal methods"},
                {"page":4,"text":"  Continued methods  "},
                {"page":5,"text":"Results\nOriginal results\nDiscussion\nOriginal discussion"}
            ],
            "sections":[
                {"title":"Introduction","start_page":2,"text":"Introduction\nOriginal\nRemaining introduction"},
                {"title":"Methods","start_page":3,"text":"Methods\nOriginal methods\n  Continued methods"},
                {"title":"Results","start_page":5,"text":"Results\nOriginal results"},
                {"title":"Discussion","start_page":5,"text":"Discussion\nOriginal discussion"}
            ]
        })).unwrap();
        let indexed = index_pages(&extraction, reliable_sections(&extraction));
        let locations: Vec<_> = indexed
            .iter()
            .map(|page| (page.page.unwrap(), page.section.as_deref()))
            .collect();
        assert_eq!(
            locations,
            [
                (1, None),
                (2, Some("Introduction")),
                (3, None),
                (4, Some("Methods")),
                (5, None)
            ]
        );
        assert_eq!(indexed[3].text, "  Continued methods  ");
    }

    #[test]
    fn summary_uses_headings_only_when_they_cover_original_text() {
        let mut extraction: PdfExtraction = serde_json::from_value(serde_json::json!({
            "page_count":3,
            "pages":[
                {"page":1,"text":"Methods\nOriginal methods"},
                {"page":2,"text":""},
                {"page":3,"text":"References\nOriginal references"}
            ],
            "sections":[
                {"title":"Methods","start_page":1,"text":"Methods\nOriginal methods"},
                {"title":"References","start_page":3,"text":"References\nOriginal references"}
            ]
        }))
        .unwrap();
        let sections = summary_sections(&extraction, reliable_sections(&extraction));
        assert_eq!(
            sections
                .iter()
                .map(|section| section.title.as_str())
                .collect::<Vec<_>>(),
            ["Methods", "References"]
        );
        extraction.sections.remove(0);
        let fallback = summary_sections(&extraction, reliable_sections(&extraction));
        assert_eq!(
            fallback
                .iter()
                .map(|section| section.title.as_str())
                .collect::<Vec<_>>(),
            ["Page 1", "Page 3"]
        );
        assert_eq!(fallback[0].text, extraction.pages[0].text);
    }
}
