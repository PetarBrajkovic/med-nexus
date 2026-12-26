mod contract;

use std::time::Duration;

use reqwest::{Client, RequestBuilder, StatusCode, Url, redirect::Policy};
use serde::{Deserialize, Serialize, de::DeserializeOwned};

pub use contract::*;

const CALL_TIMEOUT: Duration = Duration::from_secs(60);

#[derive(Clone)]
pub struct PythonClient {
    http: Client,
    base: String,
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
        Self::with_timeout(base, CALL_TIMEOUT)
    }

    pub fn with_timeout(base: &str, timeout: Duration) -> Result<Self, ClientConfigError> {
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

    pub async fn index(&self, request: &IndexRequest) -> Result<IndexResponse, PythonError> {
        self.post("/index", request).await
    }

    pub async fn search(&self, request: &SearchRequest) -> Result<SearchResponse, PythonError> {
        self.post("/search", request).await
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
