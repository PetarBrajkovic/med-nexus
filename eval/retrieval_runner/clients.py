import http.client
import json
from contextlib import contextmanager
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID

SEARCH_TIMEOUT = 60
SEARCH_ATTEMPTS = 3
RETRY_STATUSES = {429, 502, 503, 504}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def validate_ai_url(url: str) -> str:
    target = urlsplit(url)
    if (target.scheme != "http" or target.hostname != "127.0.0.1"
            or target.port is None or not 1 <= target.port <= 65535
            or url.rstrip("/") != f"http://127.0.0.1:{target.port}"):
        raise ValueError("AI URL must be a loopback origin: http://127.0.0.1:<port>")
    return url.rstrip("/")


def search_client(ai_url: str):
    endpoint = validate_ai_url(ai_url) + "/search"
    opener = build_opener(ProxyHandler({}), NoRedirect())

    def search(payload: dict) -> dict:
        request = Request(endpoint, json.dumps(payload).encode("utf-8"),
                          {"Content-Type": "application/json"}, method="POST")
        for attempt in range(SEARCH_ATTEMPTS):
            try:
                with opener.open(request, timeout=SEARCH_TIMEOUT) as response:
                    return json.load(response)
            except HTTPError as exc:
                exc.close()
                failure = f"HTTP {exc.code}"
                if exc.code not in RETRY_STATUSES:
                    raise RuntimeError(f"/search failed: {failure}") from None
            except (URLError, OSError, http.client.HTTPException):
                failure = "transport error or timeout"
            except ValueError:
                raise RuntimeError("/search returned invalid JSON") from None
            if attempt + 1 < SEARCH_ATTEMPTS:
                sleep(2 ** attempt)
        raise RuntimeError(f"/search failed after {SEARCH_ATTEMPTS} attempts: {failure}")

    return search


def lookup_pmids(connection, ids: list[str]) -> dict[str, str | None]:
    if not ids:
        return {}
    values = [UUID(document_id).hex for document_id in ids]
    placeholders = ", ".join(["UNHEX(%s)"] * len(values))
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT HEX(id), pmid FROM documents "
            "WHERE source = 'pubmed' AND status = 'indexed' "
            f"AND id IN ({placeholders})",
            values,
        )
        return {str(UUID(document_id)): pmid for document_id, pmid in cursor.fetchall()}


@contextmanager
def mysql_lookup(port: int, database: str, user: str, password: str):
    try:
        import pymysql
    except ImportError:
        raise RuntimeError("install retrieval_runner/requirements.txt for live MySQL lookup") from None
    try:
        connection = pymysql.connect(
            host="127.0.0.1", port=port, database=database, user=user, password=password,
            autocommit=True, connect_timeout=10, read_timeout=10, write_timeout=10,
        )
    except pymysql.MySQLError:
        raise RuntimeError("could not connect to evaluation MySQL with the read-only account") from None

    def resolve(ids: list[str]) -> dict[str, str | None]:
        try:
            return lookup_pmids(connection, ids)
        except pymysql.MySQLError:
            raise RuntimeError("evaluation MySQL UUID lookup failed") from None

    try:
        yield resolve
    finally:
        connection.close()
