from uuid import uuid4

import httpx
import pytest


@pytest.fixture(autouse=True)
def isolate_qdrant(request, monkeypatch):
    monkeypatch.setenv("QDRANT_COLLECTION", f"test_mednexus_{uuid4().hex}")
    if not request.node.get_closest_marker("qdrant"):
        monkeypatch.setenv("QDRANT_URL", "http://127.0.0.1:6333")

        def offline(self, request):
            raise httpx.ConnectError("offline")

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
