"""POST /api/v1/extract: extração por LLM, que veio do langextract-service (AR-50)."""

from __future__ import annotations

from api.app import app
from api.routes import extract as app_module
from domain.extracted_document import ExtractedDocument
from fastapi.testclient import TestClient

BOLETO_TEXT = (
    "Beneficiario: ACME LTDA Vencimento 10/05/2026 Valor R$ 123,45 "
    "Linha digitavel 12345.12345 12345.123456 12345.123456 1 12345678901234"
)
BOLETO_SCHEMA = {
    "schema_id": "boleto_default",
    "version": "v1",
    "fields": [{"name": "valor_boleto", "type": "decimal"}],
}


def _fake_llm(raw_text, schema_definition, **kwargs) -> ExtractedDocument:
    return ExtractedDocument(
        schema_id=schema_definition["schema_id"],
        schema_version=schema_definition["version"],
        fields={"valor_boleto": {"value": "123.45", "confidence": 0.9}},
        confidence=0.9,
        requires_human_validation=False,
    )


def test_extract_endpoint_uses_schema_definition(monkeypatch) -> None:
    monkeypatch.setattr(app_module, "extract_with_llm", _fake_llm)
    client = TestClient(app)

    response = client.post(
        "/api/v1/extract",
        json={
            "raw_text": BOLETO_TEXT,
            "layout": "boleto_bb",
            "document_type": "scanned_image",
            "schema_definition": BOLETO_SCHEMA,
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["schema_id"] == "boleto_default"
    assert data["fields"]["valor_boleto"]["value"] == "123.45"


def test_extract_endpoint_requires_schema_definition() -> None:
    client = TestClient(app)

    response = client.post("/api/v1/extract", json={"raw_text": BOLETO_TEXT})

    assert response.status_code == 422


def test_health_responds_while_extraction_blocks(monkeypatch) -> None:
    """A extração chama o LLM de forma bloqueante. Ela precisa rodar fora do event
    loop, senão /health para e a liveness do k8s mata o pod no meio da chamada."""
    import asyncio
    import threading

    import httpx

    started = threading.Event()
    release = threading.Event()
    released_in_time: list[bool] = []

    def slow_llm(raw_text, schema_definition, **kwargs) -> ExtractedDocument:
        started.set()
        released_in_time.append(release.wait(3))
        return _fake_llm(raw_text, schema_definition, **kwargs)

    monkeypatch.setattr(app_module, "extract_with_llm", slow_llm)

    async def scenario() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://le") as c:
            work = asyncio.create_task(
                c.post(
                    "/api/v1/extract",
                    json={
                        "raw_text": BOLETO_TEXT,
                        "schema_definition": BOLETO_SCHEMA,
                        "metadata": {},
                    },
                )
            )
            for _ in range(300):
                if started.is_set():
                    break
                await asyncio.sleep(0.01)
            health = await asyncio.wait_for(c.get("/health"), timeout=2)
            release.set()
            assert (await work).status_code == 200
            return health

    health = asyncio.run(scenario())

    assert health.status_code == 200
    assert released_in_time == [True]


# --- Falha do LLM não pode virar 200 com campos vazios (prod, 2026-11-28) ---

import http.client  # noqa: E402
import io  # noqa: E402
import urllib.error  # noqa: E402

import pytest  # noqa: E402
from domain import llm_extractor  # noqa: E402
from domain.llm_extractor import LLMExtractionError, extract_with_llm  # noqa: E402


def _post_extract():
    return TestClient(app).post(
        "/api/v1/extract",
        json={"raw_text": BOLETO_TEXT, "schema_definition": BOLETO_SCHEMA},
    )


@pytest.mark.parametrize(("transient", "expected_status"), [(True, 503), (False, 500)])
def test_extract_endpoint_returns_error_when_llm_fails(
    monkeypatch, transient, expected_status
) -> None:
    def failing_llm(raw_text, schema_definition, **kwargs):
        raise LLMExtractionError("OpenRouter HTTP 404: gone", transient=transient)

    monkeypatch.setattr(app_module, "extract_with_llm", failing_llm)

    response = _post_extract()

    assert response.status_code == expected_status
    body = response.json()
    assert body["error"] == "llm_extraction_failed"
    assert body["retryable"] is transient
    assert "404" in body["detail"]


def _openrouter_env(monkeypatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("EXTRACTION_MODEL", "qwen/qwen-2.5-7b-instruct")


def _raise_http(code: int):
    def fake_urlopen(req, timeout):
        raise urllib.error.HTTPError(
            req.full_url, code, "err", {}, io.BytesIO(b'{"error":{"code":%d}}' % code)
        )

    return fake_urlopen


@pytest.mark.parametrize(
    ("code", "transient"), [(404, False), (401, False), (429, True), (503, True)]
)
def test_extractor_raises_on_openrouter_http_error(
    monkeypatch, code, transient
) -> None:
    _openrouter_env(monkeypatch)
    monkeypatch.setattr(llm_extractor.urllib.request, "urlopen", _raise_http(code))

    with pytest.raises(LLMExtractionError) as exc_info:
        extract_with_llm(BOLETO_TEXT, BOLETO_SCHEMA)

    assert exc_info.value.transient is transient
    assert f"HTTP {code}" in str(exc_info.value)


def test_extractor_connection_error_is_transient_and_read_timeout_is_not(
    monkeypatch,
) -> None:
    _openrouter_env(monkeypatch)

    def refused(req, timeout):
        raise urllib.error.URLError(ConnectionRefusedError("refused"))

    monkeypatch.setattr(llm_extractor.urllib.request, "urlopen", refused)
    with pytest.raises(LLMExtractionError) as exc_info:
        extract_with_llm(BOLETO_TEXT, BOLETO_SCHEMA)
    assert exc_info.value.transient is True

    def read_timeout(req, timeout):
        raise TimeoutError("timed out")

    monkeypatch.setattr(llm_extractor.urllib.request, "urlopen", read_timeout)
    with pytest.raises(LLMExtractionError) as exc_info:
        extract_with_llm(BOLETO_TEXT, BOLETO_SCHEMA)
    assert exc_info.value.transient is False


@pytest.mark.parametrize(
    "error",
    [
        ConnectionResetError(104, "Connection reset by peer"),
        http.client.RemoteDisconnected("Remote end closed connection"),
        BrokenPipeError(32, "Broken pipe"),
    ],
)
def test_extractor_dropped_connection_is_transient(monkeypatch, error) -> None:
    # AR-97: em hml, um `Connection reset by peer` saiu como retryable=false e
    # a extração ficou failed em vez de ganhar nova tentativa.
    _openrouter_env(monkeypatch)

    def dropped(req, timeout):
        raise error

    monkeypatch.setattr(llm_extractor.urllib.request, "urlopen", dropped)
    with pytest.raises(LLMExtractionError) as exc_info:
        extract_with_llm(BOLETO_TEXT, BOLETO_SCHEMA)
    assert exc_info.value.transient is True


def test_extractor_missing_api_key_raises(monkeypatch) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("EXTRACTION_MODEL", "some/model")

    with pytest.raises(LLMExtractionError) as exc_info:
        extract_with_llm(BOLETO_TEXT, BOLETO_SCHEMA)
    assert exc_info.value.transient is False


def test_extractor_missing_model_raises_without_falling_back(monkeypatch) -> None:
    # O OPENROUTER_MODEL é o modelo de visão do OCR: não serve de fallback (AR-50).
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_MODEL", "vision/model")
    monkeypatch.delenv("EXTRACTION_MODEL", raising=False)
    monkeypatch.setattr(
        llm_extractor.urllib.request,
        "urlopen",
        lambda *a, **k: pytest.fail("não deveria chamar o OpenRouter"),
    )

    with pytest.raises(LLMExtractionError, match="EXTRACTION_MODEL") as exc_info:
        extract_with_llm(BOLETO_TEXT, BOLETO_SCHEMA)
    assert exc_info.value.transient is False


def test_extract_passes_tenant_and_document_from_metadata(monkeypatch) -> None:
    # AR-68: o core manda metadata.tenant_id e metadata.document_id; antes os
    # logs do extractor saíam com tenant=unknown.
    seen: dict = {}

    def capture(raw_text, schema_definition, **kwargs) -> ExtractedDocument:
        seen.update(kwargs)
        return _fake_llm(raw_text, schema_definition)

    monkeypatch.setattr(app_module, "extract_with_llm", capture)
    response = TestClient(app).post(
        "/api/v1/extract",
        json={
            "raw_text": BOLETO_TEXT,
            "layout": "boleto",
            "document_type": "boleto",
            "schema_definition": BOLETO_SCHEMA,
            "metadata": {"tenant_id": "tenant_demo", "document_id": "doc-1"},
        },
    )

    assert response.status_code == 200
    assert seen == {"tenant_id": "tenant_demo", "document_id": "doc-1"}


def test_extract_without_metadata_logs_unknown(monkeypatch) -> None:
    seen: dict = {}

    def capture(raw_text, schema_definition, **kwargs) -> ExtractedDocument:
        seen.update(kwargs)
        return _fake_llm(raw_text, schema_definition)

    monkeypatch.setattr(app_module, "extract_with_llm", capture)
    response = TestClient(app).post(
        "/api/v1/extract",
        json={"raw_text": BOLETO_TEXT, "schema_definition": BOLETO_SCHEMA},
    )

    assert response.status_code == 200
    assert seen == {"tenant_id": "unknown", "document_id": "unknown"}
