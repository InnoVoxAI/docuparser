"""AR-64: token interno nas rotas de negócio do backend-ocr."""

from __future__ import annotations

import logging

import pytest
from api.app import app
from fastapi.testclient import TestClient

TOKEN = "ocr-test-token"

client = TestClient(app)


@pytest.fixture
def token_configured(monkeypatch):
    monkeypatch.setenv("DOCUPARSE_INTERNAL_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("DEPLOYMENT_ENVIRONMENT", "")


def test_engines_with_correct_token(token_configured):
    response = client.get(
        "/api/v1/engines", headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert response.status_code == 200


def test_engines_without_token_is_401(token_configured):
    assert client.get("/api/v1/engines").status_code == 401


def test_process_without_token_is_401_before_reading_file(token_configured):
    response = client.post(
        "/api/v1/process", files={"file": ("a.pdf", b"%PDF-1.4", "application/pdf")}
    )
    assert response.status_code == 401


@pytest.mark.parametrize("mode", ["enforce", "warn"])
def test_wrong_token_is_401(token_configured, monkeypatch, mode):
    monkeypatch.setenv("DOCUPARSE_INTERNAL_TOKEN_MODE", mode)
    response = client.get("/api/v1/engines", headers={"Authorization": "Bearer x"})
    assert response.status_code == 401


def test_warn_mode_tolerates_missing_header_and_logs(
    token_configured, monkeypatch, caplog
):
    monkeypatch.setenv("DOCUPARSE_INTERNAL_TOKEN_MODE", "warn")
    with caplog.at_level(logging.WARNING, logger="api.internal_auth"):
        response = client.get("/api/v1/engines")
    assert response.status_code == 200
    assert "internal_token_missing path=/api/v1/engines" in caplog.text


def test_missing_token_outside_dev_is_503(monkeypatch):
    monkeypatch.setenv("DOCUPARSE_INTERNAL_SERVICE_TOKEN", "")
    monkeypatch.delenv("DEPLOYMENT_ENVIRONMENT", raising=False)
    assert client.get("/api/v1/engines").status_code == 503


def test_missing_token_in_dev_is_open():
    # conftest: token vazio e DEPLOYMENT_ENVIRONMENT=test
    assert client.get("/api/v1/engines").status_code == 200


@pytest.mark.parametrize("path", ["/health", "/ready", "/"])
def test_probes_and_root_stay_open(token_configured, monkeypatch, path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_MODEL", "m")
    assert client.get(path).status_code == 200
