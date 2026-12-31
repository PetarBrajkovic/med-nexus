use std::collections::HashSet;

use axum::{
    Json,
    extract::{State, rejection::JsonRejection},
};
use serde::{Deserialize, Serialize};

use crate::{
    AppState,
    audit::{self, Event},
    auth::SignedIn,
    db::documents,
    error::AppError,
    history::{self, HistoryKind},
    python::{AnswerResponse, Citation, KeyFinding, PythonError, SearchChunk},
};

#[derive(Deserialize)]
#[serde(untagged, deny_unknown_fields, expecting = "a question object")]
pub(crate) enum Question {
    Object { question: String },
}

#[derive(Serialize)]
pub(crate) struct Answer {
    abstained: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    reason: Option<String>,
    answer: Option<String>,
    key_findings: Vec<KeyFinding>,
    citations: Vec<EnrichedCitation>,
    chunks: Vec<SearchChunk>,
}

#[derive(Serialize)]
struct EnrichedCitation {
    #[serde(flatten)]
    citation: Citation,
    title: String,
    pmid: Option<String>,
    url: Option<String>,
}

pub(crate) async fn answer(
    SignedIn(user): SignedIn,
    State(state): State<AppState>,
    body: Result<Json<Question>, JsonRejection>,
) -> Result<Json<Answer>, AppError> {
    let Json(Question::Object { question }) =
        body.map_err(|error| AppError::BadRequest(error.to_string()))?;
    if question.trim().is_empty() {
        return Err(AppError::BadRequest("expected a question".into()));
    }

    let response = state.python.answer(&question).await?;
    validate(&response)?;

    let mut ids: Vec<_> = response
        .citations
        .iter()
        .map(|citation| citation.document_id)
        .collect::<HashSet<_>>()
        .into_iter()
        .collect();
    ids.sort_unstable();
    let metadata = documents::evidence_metadata(&state.pool, &ids).await?;
    let mut citations = Vec::with_capacity(response.citations.len());
    for citation in response.citations {
        let doc = metadata
            .get(&citation.document_id)
            .ok_or(PythonError::InvalidAnswer("citation document is missing"))?;
        citations.push(EnrichedCitation {
            citation,
            title: doc.title.clone(),
            pmid: doc.pmid.clone(),
            url: doc.pubmed_url(),
        });
    }

    let answer = Answer {
        abstained: response.abstained,
        reason: response.reason,
        answer: response.answer,
        key_findings: response.key_findings,
        citations,
        chunks: response.chunks,
    };
    let mut tx = state.pool.begin().await?;
    history::append(
        &mut *tx,
        user.id,
        HistoryKind::Answer,
        &question,
        answer.abstained,
        &answer,
    )
    .await?;
    audit::append(
        &mut *tx,
        Event::QuestionAsked {
            actor: user.id,
            document_ids: &ids,
        },
    )
    .await?;
    tx.commit().await?;
    Ok(Json(answer))
}

fn validate(response: &AnswerResponse) -> Result<(), PythonError> {
    use PythonError::InvalidAnswer;

    if response.abstained {
        if response.reason.as_deref() != Some("insufficient_evidence")
            || response.answer.is_some()
            || !response.key_findings.is_empty()
            || !response.citations.is_empty()
        {
            return Err(InvalidAnswer("inconsistent abstention"));
        }
        return Ok(());
    }

    let text = response
        .answer
        .as_deref()
        .filter(|text| !text.trim().is_empty())
        .ok_or(InvalidAnswer("answer text is missing"))?;
    if response.reason.is_some() {
        return Err(InvalidAnswer("answered response has an abstention reason"));
    }

    let mut chunks = HashSet::new();
    for chunk in &response.chunks {
        if !chunks.insert((chunk.document_id, chunk.chunk_index)) {
            return Err(InvalidAnswer("duplicate chunk reference"));
        }
    }
    let mut markers = HashSet::new();
    for citation in &response.citations {
        if citation.marker == 0 || !markers.insert(citation.marker) {
            return Err(InvalidAnswer("invalid or duplicate citation marker"));
        }
        if !chunks.contains(&(citation.document_id, citation.chunk_index)) {
            return Err(InvalidAnswer("citation chunk is missing"));
        }
    }

    let mut cited_inline = false;
    for marker in text
        .split('[')
        .skip(1)
        .filter_map(|part| part.split_once(']').map(|(marker, _)| marker))
        .filter(|marker| !marker.is_empty() && marker.bytes().all(|byte| byte.is_ascii_digit()))
    {
        if !marker
            .parse::<u32>()
            .is_ok_and(|marker| markers.contains(&marker))
        {
            return Err(InvalidAnswer("unknown inline citation marker"));
        }
        cited_inline = true;
    }
    if !cited_inline {
        return Err(InvalidAnswer("answer has no inline citations"));
    }
    for finding in &response.key_findings {
        if finding.text.trim().is_empty() {
            return Err(InvalidAnswer("finding text is missing"));
        }
        if finding.citations.is_empty() {
            return Err(InvalidAnswer("finding has no citations"));
        }
        if finding
            .citations
            .iter()
            .any(|marker| !markers.contains(marker))
        {
            return Err(InvalidAnswer("unknown finding citation marker"));
        }
    }
    Ok(())
}
