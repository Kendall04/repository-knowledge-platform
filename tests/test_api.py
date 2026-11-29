from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from rkp.api import create_app


@pytest.fixture
def client(workspace) -> TestClient:
    return TestClient(create_app(workspace))


def test_ask_returns_answer_with_citations_and_no_internals(client):
    response = client.post("/v1/projects/demo/ask", json={"question": "What happens when the NAT fails?"})
    body = response.json()
    assert response.status_code == 200 and body["status"] == "answered"
    assert body["citations"][0]["url"].startswith("https://github.com/acme/demo/blob/")
    assert set(body) == {"status", "answer", "language", "citations", "snapshot", "cached"}


def test_project_info_and_unknown_project(client):
    info = client.get("/v1/projects/demo").json()
    assert info["name"] == "Demo Project" and len(info["snapshot"]["sha"]) == 40
    assert client.get("/v1/projects/nope").status_code == 404
    assert client.post("/v1/projects/nope/ask", json={"question": "hello there"}).status_code == 404


def test_invalid_questions_are_rejected(client):
    assert client.post("/v1/projects/demo/ask", json={"question": "a"}).status_code == 400
    assert client.post("/v1/projects/demo/ask", json={"question": "x" * 5000}).status_code == 422
    assert client.post("/v1/projects/demo/ask", json={}).status_code == 422
    big = client.post("/v1/projects/demo/ask", content=b"x" * 20_000, headers={"content-type": "application/json"})
    assert big.status_code == 413


def test_rate_limit_per_client(client):
    codes = [
        client.post("/v1/projects/demo/ask", json={"question": f"question {i} please"}).status_code
        for i in range(4)
    ]
    assert codes == [200, 200, 200, 429]


def test_cors_allows_only_configured_origins(client):
    allowed = client.get("/v1/projects/demo", headers={"Origin": "http://site.test"})
    assert allowed.headers["access-control-allow-origin"] == "http://site.test"

    denied = client.post(
        "/v1/projects/demo/ask", json={"question": "hello there"}, headers={"Origin": "http://evil.test"}
    )
    assert denied.status_code == 403 and "access-control-allow-origin" not in denied.headers

    preflight = client.options(
        "/v1/projects/demo/ask",
        headers={"Origin": "http://site.test", "Access-Control-Request-Method": "POST"},
    )
    assert preflight.status_code == 204
    assert client.options("/v1/projects/demo/ask", headers={"Origin": "http://evil.test"}).status_code == 403


def test_widget_and_playground_are_served(client):
    widget = client.get("/widget.js")
    assert "customElements.define" in widget.text
    assert "innerHTML" not in widget.text
    page = client.get("/playground/demo")
    assert 'project="demo"' in page.text
    assert "script-src 'self'" in page.headers["content-security-policy"]
