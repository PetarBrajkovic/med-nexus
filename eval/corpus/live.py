import http.cookiejar
import json
import re
from collections import Counter
from contextlib import closing
from urllib.error import HTTPError, URLError
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID

from . import NEIGHBORS, valid_pmid


def local_origin(value: str) -> str:
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", value)
    if not match or int(match[1]) > 65535:
        raise ValueError("service origin must be http://127.0.0.1:<explicit-port>, without a path")
    return value


def isolated_target(rust: str, python: str, qdrant: str, collection: str,
                    mysql_port: int, database: str) -> dict:
    for name in (database, collection):
        if not re.fullmatch(r"eval_[a-z0-9_]{1,58}", name):
            raise ValueError("use disposable MySQL schema and Qdrant collection names prefixed eval_")
    origins = [local_origin(origin) for origin in (rust, python, qdrant)]
    if (not 0 < mysql_port <= 65535
            or len({mysql_port, *(int(origin.rsplit(":", 1)[1]) for origin in origins)}) != 4):
        raise ValueError("use distinct local ports for Rust, Python, Qdrant and MySQL")
    return {"rust": rust, "python": python, "qdrant": qdrant, "collection": collection,
            "mysql_port": mysql_port, "database": database}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Service:
    def __init__(self, origin: str):
        self.origin = local_origin(origin)
        self.cookies = http.cookiejar.CookieJar()
        self.opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPCookieProcessor(self.cookies))

    def json(self, method: str, path: str, expected: int, body: dict | None = None) -> dict:
        headers = {"Accept": "application/json"}
        if body is not None:
            headers.update({"Content-Type": "application/json", "Origin": self.origin})
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = Request(self.origin + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=90) as response:
                if response.status != expected:
                    raise ValueError(f"{method} {path}: unexpected HTTP {response.status}")
                result = json.load(response)
        except HTTPError as exc:
            exc.close()
            raise ValueError(f"{method} {path}: HTTP {exc.code}") from None
        except (URLError, OSError) as exc:
            raise ValueError(f"{method} {path}: {type(exc).__name__}") from None
        if not isinstance(result, dict):
            raise ValueError(f"{method} {path}: expected a JSON object")
        return result


def resolve_neighbors(service: Service, seed: str) -> list[str]:
    data = service.json("POST", "/pubmed/resolve", 200,
                        {"pmids": [seed], "similar_per_pmid": NEIGHBORS})
    pmids = data.get("pmids")
    if not isinstance(pmids, list) or pmids[:1] != [seed]:
        raise ValueError(f"resolver did not echo seed {seed}")
    return pmids[1:]


def login(rust: Service, email: str, password: str) -> None:
    profile = rust.json("POST", "/api/login", 200, {"email": email, "password": password})
    if profile.get("role") != "admin" or not any(c.name == "mednexus_session" for c in rust.cookies):
        raise ValueError("Rust login did not establish an admin session")


def submit(rust: Service, pmids: list[str]) -> int:
    receipt = rust.json("POST", "/api/imports/pubmed", 202, {"pmids": pmids, "similar_per_pmid": 0})
    job_id = receipt.get("job_id")
    if type(job_id) is not int or job_id <= 0:
        raise ValueError("Rust import returned an invalid job ID")
    return job_id


def mysql_documents(target: dict, user: str, password: str) -> dict:
    try:
        import pymysql
    except ImportError:
        raise ValueError("install corpus/requirements.txt for MySQL verification") from None
    try:
        with closing(pymysql.connect(
            host="127.0.0.1", port=target["mysql_port"], database=target["database"],
            user=user, password=password, autocommit=True, connect_timeout=5, read_timeout=30,
        )) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT id, source, pmid, status, deleting FROM documents")
            records = cursor.fetchall()
    except pymysql.Error as exc:
        raise ValueError(f"MySQL document read failed ({type(exc).__name__}); check reader setup") from None
    rows = {}
    seen = set()
    for key, source, pmid, status, deleting in records:
        doc = str(UUID(bytes=key))
        if (doc in rows or source not in ("pubmed", "pdf") or deleting not in (0, 1)
                or status not in ("pending", "failed", "indexed")
                or (source == "pubmed" and (not valid_pmid(pmid) or pmid in seen))):
            raise ValueError("invalid or duplicate MySQL document membership")
        rows[doc] = {"source": source, "pmid": pmid, "status": status, "deleting": bool(deleting)}
        if source == "pubmed":
            seen.add(pmid)
    return rows


def qdrant_documents(service: Service, collection: str) -> dict:
    ids = set()
    offsets = set()
    counts = Counter()
    offset = None
    while True:
        request = {"limit": 256, "with_payload": ["document_id"], "with_vector": False}
        if offset is not None:
            request["offset"] = offset
        data = service.json("POST", f"/collections/{collection}/points/scroll", 200, request)
        result = data.get("result")
        if (not isinstance(result, dict) or not isinstance(result.get("points"), list)
                or "next_page_offset" not in result):
            raise ValueError("invalid Qdrant scroll response")
        for point in result["points"]:
            if not isinstance(point, dict) or not isinstance(point.get("payload"), dict):
                raise ValueError("Qdrant point lacks membership payload")
            try:
                point_id = str(UUID(point["id"]))
                doc = str(UUID(point["payload"]["document_id"]))
            except (KeyError, ValueError, TypeError, AttributeError):
                raise ValueError("Qdrant point lacks app-generated UUIDs") from None
            if point_id in ids:
                raise ValueError("duplicate Qdrant point during scroll")
            ids.add(point_id)
            counts[doc] += 1
        offset = result["next_page_offset"]
        if offset is None:
            return dict(counts)
        if not isinstance(offset, str) or offset in offsets or not result["points"]:
            raise ValueError("Qdrant scroll did not advance")
        offsets.add(offset)
