import os
from uuid import uuid4

import httpx
import pytest
from qdrant_client import QdrantClient


@pytest.fixture(autouse=True)
def isolate_qdrant(request, monkeypatch):
    monkeypatch.setenv("QDRANT_COLLECTION", f"test_mednexus_{uuid4().hex}")
    if not request.node.get_closest_marker("qdrant"):
        monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")

        def offline(self, request):
            raise httpx.ConnectError("offline")

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)


@pytest.fixture
def collection(monkeypatch):
    url = os.getenv("QDRANT_TEST_URL")
    if not url:
        pytest.skip("Set QDRANT_TEST_URL to run live Qdrant tests")
    monkeypatch.setenv("QDRANT_URL", url)
    name = os.environ["QDRANT_COLLECTION"]
    db = QdrantClient(url=url, trust_env=False)
    try:
        yield db, name
    finally:
        db.delete_collection(name)
        db.close()
