"""AR-68: aviso com → core com timeout configurável, `timeout` separado de `failed`
e o erro no texto do log (sem formatter, o `extra` não aparece)."""

from __future__ import annotations

import io
import logging
import socket
import urllib.error

import pytest

URL = "http://core.test/api/ocr/events/document-received"
PAYLOAD = {"document_id": "doc-1", "tenant_id": "tenant-demo"}


class _Response:
    status = 201

    def __enter__(self):
        return self

    def __exit__(self, *exc):  # noqa: ANN002
        return False


@pytest.fixture
def sync(monkeypatch):
    from services import document_ingest

    monkeypatch.setattr(
        document_ingest.settings, "backend_core_document_received_url", URL
    )
    monkeypatch.setattr(document_ingest.settings, "internal_service_token", "s3cret")
    monkeypatch.setattr(document_ingest.settings, "core_sync_timeout_seconds", 15.0)
    return document_ingest


def _messages(caplog) -> str:
    return "\n".join(record.getMessage() for record in caplog.records)


def test_success_logs_status_and_elapsed(sync, monkeypatch, caplog) -> None:
    seen = {}

    def fake_urlopen(request, timeout):  # noqa: ANN001
        seen["timeout"] = timeout
        return _Response()

    monkeypatch.setattr(sync.urllib.request, "urlopen", fake_urlopen)
    with caplog.at_level(logging.INFO, logger=sync.logger.name):
        status = sync._sync_document_received_to_core(
            PAYLOAD, tenant_slug="demo"
        ).status

    assert status == "synced:201"
    assert seen["timeout"] == 15.0
    text = _messages(caplog)
    assert "document_received_core_synced" in text
    assert "document_id=doc-1" in text
    assert "status=201" in text
    assert "elapsed_ms=" in text


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("timed out"),  # leitura: socket.timeout é TimeoutError
        urllib.error.URLError(socket.timeout("timed out")),  # connect
    ],
)
def test_timeout_is_its_own_status(sync, monkeypatch, caplog, error) -> None:
    def fake_urlopen(request, timeout):  # noqa: ANN001
        raise error

    monkeypatch.setattr(sync.urllib.request, "urlopen", fake_urlopen)
    with caplog.at_level(logging.INFO, logger=sync.logger.name):
        status = sync._sync_document_received_to_core(PAYLOAD).status

    assert status == "timeout"
    text = _messages(caplog)
    assert "document_received_core_sync_timeout" in text
    assert "timeout_s=15.0" in text
    assert f"url={URL}" in text
    assert "o core pode ter criado o documento" in text
    assert "s3cret" not in text


def test_http_500_is_failed_with_the_error_in_the_text(
    sync, monkeypatch, caplog
) -> None:
    def fake_urlopen(request, timeout):  # noqa: ANN001
        raise urllib.error.HTTPError(
            URL, 500, "Internal Server Error", hdrs=None, fp=io.BytesIO(b"{}")
        )

    monkeypatch.setattr(sync.urllib.request, "urlopen", fake_urlopen)
    with caplog.at_level(logging.INFO, logger=sync.logger.name):
        status = sync._sync_document_received_to_core(PAYLOAD).status

    assert status == "failed"
    text = _messages(caplog)
    assert "document_received_core_sync_failed" in text
    assert "http_status=500" in text
    assert "error_type=HTTPError" in text
    assert "Internal Server Error" in text
    assert "s3cret" not in text


def test_connection_refused_is_failed(sync, monkeypatch, caplog) -> None:
    # AR-60: repete 3 vezes; o retry tem testes próprios em test_core_sync_retry.py.
    def fake_urlopen(request, timeout):  # noqa: ANN001
        raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))

    monkeypatch.setattr(sync.urllib.request, "urlopen", fake_urlopen)
    with caplog.at_level(logging.INFO, logger=sync.logger.name):
        status = sync._sync_document_received_to_core(PAYLOAD).status

    assert status == "failed"
    text = _messages(caplog)
    assert "error_type=URLError" in text
    assert "Connection refused" in text
    assert "http_status=None" in text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, 15.0),
        ("30", 30.0),
        ("2.5", 2.5),
        ("abc", 15.0),
        ("0", 15.0),
        ("-1", 15.0),
    ],
)
def test_timeout_env(monkeypatch, raw, expected) -> None:
    import config

    if raw is None:
        monkeypatch.delenv("DOCUPARSE_CORE_SYNC_TIMEOUT_SECONDS", raising=False)
    else:
        monkeypatch.setenv("DOCUPARSE_CORE_SYNC_TIMEOUT_SECONDS", raw)
    assert (
        config._positive_float_env("DOCUPARSE_CORE_SYNC_TIMEOUT_SECONDS", 15.0)
        == expected
    )


@pytest.mark.parametrize(
    ("tenant_slug", "expected"),
    [("demo", "demo"), ("", "tenant-demo")],
)
def test_x_tenant_header_falls_back_to_event_tenant_id(
    sync, monkeypatch, tenant_slug, expected
) -> None:
    """AR-96: e-mail, IMAP e WhatsApp não têm slug; sem X-Tenant o core devolve
    400 e o documento só entrava pelo replay."""
    seen = {}

    def fake_urlopen(request, timeout):  # noqa: ANN001
        seen["x_tenant"] = request.get_header("X-tenant")
        return _Response()

    monkeypatch.setattr(sync.urllib.request, "urlopen", fake_urlopen)
    status = sync._sync_document_received_to_core(
        PAYLOAD, tenant_slug=tenant_slug
    ).status

    assert status == "synced:201"
    assert seen["x_tenant"] == expected
