"""AR-64: token interno no /api/v1/extract do langextract."""

from __future__ import annotations

import pytest
from api import app as app_module
from api.app import app
from fastapi.testclient import TestClient
from test_langextract_service import BOLETO_SCHEMA, BOLETO_TEXT, _fake_llm

TOKEN = "lx-test-token"
PAYLOAD = {"raw_text": BOLETO_TEXT, "schema_definition": BOLETO_SCHEMA}

client = TestClient(app)


@pytest.fixture(autouse=True)
def fake_llm(monkeypatch):
    monkeypatch.setattr(app_module, "extract_with_llm", _fake_llm)


@pytest.fixture
def token_configured(monkeypatch):
    monkeypatch.setenv("DOCUPARSE_INTERNAL_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("DEPLOYMENT_ENVIRONMENT", "")


def test_extract_with_correct_token(token_configured):
    response = client.post(
        "/api/v1/extract",
        json=PAYLOAD,
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200


def test_extract_without_token_is_401(token_configured):
    assert client.post("/api/v1/extract", json=PAYLOAD).status_code == 401


def test_extract_warn_mode_tolerates_missing_header(token_configured, monkeypatch):
    monkeypatch.setenv("DOCUPARSE_INTERNAL_TOKEN_MODE", "warn")
    assert client.post("/api/v1/extract", json=PAYLOAD).status_code == 200
    response = client.post(
        "/api/v1/extract", json=PAYLOAD, headers={"Authorization": "Bearer x"}
    )
    assert response.status_code == 401


def test_extract_missing_token_outside_dev_is_503(monkeypatch):
    monkeypatch.setenv("DOCUPARSE_INTERNAL_SERVICE_TOKEN", "")
    monkeypatch.delenv("DEPLOYMENT_ENVIRONMENT", raising=False)
    assert client.post("/api/v1/extract", json=PAYLOAD).status_code == 503


@pytest.mark.parametrize("path", ["/health", "/ready"])
def test_probes_stay_open(token_configured, path):
    assert client.get(path).status_code == 200
