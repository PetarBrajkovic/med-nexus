mod contract;

use std::time::Duration;

use reqwest::{Client, RequestBuilder, StatusCode, Url, multipart, redirect::Policy};
use serde::{Deserialize, Serialize, de::DeserializeOwned};

pub use contract::*;

const CALL_TIMEOUT: Duration = Duration::from_secs(60);
const ANSWER_TIMEOUT: Duration = Duration::from_secs(180);
const SUMMARY_TIMEOUT: Duration = Duration::from_secs(15 * 60);

#[derive(Clone)]
pub struct PythonClient {
    http: Client,
    base: String,
    answer_timeout: Duration,
    summary_timeout: Duration,
}

#[derive(Debug, thiserror::Error)]
pub enum ClientConfigError {
    #[error(
        "PYTHON_URL must be an absolute HTTP(S) base URL without credentials, query or fragment"
    )]
    InvalidBase,
    #[error("could not build HTTP client")]
    Build(#[source] reqwest::Error),
}

#[derive(Debug, thiserror::Error)]
pub enum PythonError {
    #[error("Python call timed out")]
    Timeout(#[source] reqwest::Error),
    #[error("could not connect to Python")]
    Unavailable(#[source] reqwest::Error),
    #[error("invalid response from Python")]
    InvalidResponse(#[source] reqwest::Error),
    #[error("invalid answer from Python: {0}")]
    InvalidAnswer(&'static str),
    #[error("Python document deletion returned {0}")]
    DeleteRejected(StatusCode),
    #[error("Python call {endpoint} returned {status}")]
    Http {
        endpoint: String,
        status: StatusCode,
        detail: Option<serde_json::Value>,
    },
}

impl From<reqwest::Error> for PythonError {
    fn from(error: reqwest::Error) -> Self {
        if error.is_timeout() {
            Self::Timeout(error)
        } else if error.is_connect() {
            Self::Unavailable(error)
        } else {
            Self::InvalidResponse(error)
        }
    }
}

#[derive(Deserialize)]
struct ErrorBody {
    detail: serde_json::Value,
}

impl PythonClient {
    pub fn new(base: &str) -> Result<Self, ClientConfigError> {
        Self::with_timeouts(base, CALL_TIMEOUT, ANSWER_TIMEOUT, SUMMARY_TIMEOUT)
    }

    pub fn with_timeout(base: &str, timeout: Duration) -> Result<Self, ClientConfigError> {
        Self::with_timeouts(base, timeout, timeout, timeout)
    }

    fn with_timeouts(
        base: &str,
        timeout: Duration,
        answer_timeout: Duration,
        summary_timeout: Duration,
    ) -> Result<Self, ClientConfigError> {
        let base = Url::parse(base).map_err(|_| ClientConfigError::InvalidBase)?;
        if !matches!(base.scheme(), "http" | "https")
            || base.host().is_none()
            || !base.username().is_empty()
            || base.password().is_some()
            || base.query().is_some()
            || base.fragment().is_some()
        {
            return Err(ClientConfigError::InvalidBase);
        }
        let http = Client::builder()
            .timeout(timeout)
            .no_proxy()
            .redirect(Policy::none())
            .build()
            .map_err(ClientConfigError::Build)?;
        Ok(Self {
            http,
            base: base.as_str().trim_end_matches('/').to_owned(),
            answer_timeout,
            summary_timeout,
        })
    }

    pub async fn health(&self) -> Result<HealthResponse, PythonError> {
        let request = self.http.get(format!("{}/health", self.base));
        self.send(request).await
    }

    pub async fn resolve(
        &self,
        request: &ResolveRequest<'_>,
    ) -> Result<ResolveResponse, PythonError> {
        self.post("/pubmed/resolve", request).await
    }

    pub async fn fetch(&self, request: &FetchRequest<'_>) -> Result<FetchResponse, PythonError> {
        self.post("/pubmed/fetch", request).await
    }

    pub async fn extract_pdf(&self, bytes: Vec<u8>) -> Result<PdfExtraction, PythonError> {
        let part = multipart::Part::bytes(bytes)
            .file_name("document.pdf")
            .mime_str("application/pdf")?;
        let request = self
            .http
            .post(format!("{}/pdf/extract", self.base))
            .multipart(multipart::Form::new().part("file", part));
        self.send(request).await
    }

    pub async fn summarize(
        &self,
        body: &SummaryRequest<'_>,
    ) -> Result<SummaryResponse, PythonError> {
        let request = self
            .http
            .post(format!("{}/summarize", self.base))
            .timeout(self.summary_timeout)
            .json(body);
        self.send(request).await
    }

    pub async fn index(&self, request: &IndexRequest) -> Result<IndexResponse, PythonError> {
        self.post("/index", request).await
    }

    pub async fn delete_document(&self, id: uuid::Uuid) -> Result<(), PythonError> {
        let response = self
            .http
            .delete(format!("{}/documents/{id}", self.base))
            .send()
            .await?;
        let status = response.status();
        if status == StatusCode::NO_CONTENT {
            Ok(())
        } else {
            Err(PythonError::DeleteRejected(status))
        }
    }

    pub async fn search(&self, request: &SearchRequest) -> Result<SearchResponse, PythonError> {
        self.post("/search", request).await
    }

    pub async fn answer(&self, question: &str) -> Result<AnswerResponse, PythonError> {
        let request = self
            .http
            .post(format!("{}/answer", self.base))
            .timeout(self.answer_timeout)
            .json(&AnswerRequest {
                question,
                top_k: 8,
                use_retrieval: true,
            });
        let contract::JsonObject(answer) = self.send(request).await?;
        Ok(answer)
    }

    async fn post<T: DeserializeOwned>(
        &self,
        path: &str,
        body: &impl Serialize,
    ) -> Result<T, PythonError> {
        let request = self.http.post(format!("{}{path}", self.base)).json(body);
        self.send(request).await
    }

    async fn send<T: DeserializeOwned>(&self, request: RequestBuilder) -> Result<T, PythonError> {
        let response = request.send().await?;
        let status = response.status();
        if status.is_success() {
            return Ok(response.json().await?);
        }

        let endpoint = response.url().path().to_owned();
        let detail = match response.json::<ErrorBody>().await {
            Ok(body) => Some(body.detail),
            Err(error) if error.is_timeout() => return Err(error.into()),
            Err(_) => None,
        };
        Err(PythonError::Http {
            endpoint,
            status,
            detail,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use wiremock::{Mock, MockServer, ResponseTemplate, matchers::path};

    #[tokio::test]
    async fn answer_and_summary_use_extended_deadlines() {
        let server = MockServer::start().await;
        for (endpoint, body) in [
            ("/search", serde_json::json!({"chunks": []})),
            (
                "/summarize",
                serde_json::json!({"document_summary": "Summary", "section_summaries": []}),
            ),
            (
                "/answer",
                serde_json::json!({
                    "abstained": true, "reason": "insufficient_evidence", "answer": null,
                    "key_findings": [], "citations": [], "chunks": []
                }),
            ),
        ] {
            Mock::given(path(endpoint))
                .respond_with(
                    ResponseTemplate::new(200)
                        .set_body_json(body)
                        .set_delay(Duration::from_millis(700)),
                )
                .expect(1)
                .mount(&server)
                .await;
        }
        let ai = PythonClient::with_timeouts(
            &server.uri(),
            Duration::from_millis(400),
            Duration::from_secs(5),
            Duration::from_secs(5),
        )
        .unwrap();
        let request = SearchRequest {
            query: "trial".into(),
            top_k: 8,
        };
        let summary_request = SummaryRequest {
            document_id: uuid::Uuid::nil(),
            sections: vec![],
        };
        let (search, answer, summary) = tokio::join!(
            ai.search(&request),
            ai.answer("trial"),
            ai.summarize(&summary_request)
        );
        assert!(matches!(search, Err(PythonError::Timeout(_))));
        assert!(answer.unwrap().abstained);
        assert_eq!(summary.unwrap().document_summary, "Summary");
    }
}
