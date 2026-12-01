"""AR-60: retry só para falhas rápidas e marcador de pendência quando o aviso falha."""

from __future__ import annotations

import io
import json
import logging
import socket
import urllib.error

import pytest

URL = "http://core.test/api/ocr/events/document-received"
PAYLOAD = {"document_id": "doc-1", "tenant_id": "tenant-demo", "event_id": "ev-1"}


class _Response:
    status = 201

    def __enter__(self):
        return self

    def __exit__(self, *exc):  # noqa: ANN002
        return False


def _http(code: int):
    return urllib.error.HTTPError(URL, code, "erro", hdrs=None, fp=io.BytesIO(b"{}"))


@pytest.fixture
def sync(monkeypatch):
    from services import document_ingest

    monkeypatch.setattr(
        document_ingest.settings, "backend_core_document_received_url", URL
    )
    monkeypatch.setattr(document_ingest.settings, "internal_service_token", "")
    return document_ingest


def _script(monkeypatch, sync, outcomes: list):
    """`urlopen` falso que devolve/levanta cada item da lista, em ordem."""
    bodies: list[bytes] = []

    def fake_urlopen(request, timeout):  # noqa: ANN001
        bodies.append(request.data)
        outcome = outcomes[len(bodies) - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(sync.urllib.request, "urlopen", fake_urlopen)
    return bodies


def test_503_is_retried_with_backoff_and_the_same_payload(
    sync, monkeypatch, _no_core_sync_backoff
) -> None:
    bodies = _script(monkeypatch, sync, [_http(503), _http(503), _Response()])

    result = sync._upload_document_to_core(PAYLOAD, b"%PDF fake")

    assert result.status == "synced:201"
    assert result.attempts == 3
    assert _no_core_sync_backoff == [0.5, 1.5]
    assert len(set(bodies)) == 1  # mesmo event_id: o core deduplica


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")),
        ConnectionResetError(104, "Connection reset by peer"),
        urllib.error.URLError(socket.gaierror(-2, "Name or service not known")),
        _http(502),
        _http(504),
    ],
)
def test_fast_failures_stop_after_three_attempts(
    sync, monkeypatch, caplog, _no_core_sync_backoff, error
) -> None:
    bodies = _script(monkeypatch, sync, [error, error, error, _Response()])

    with caplog.at_level(logging.WARNING, logger=sync.logger.name):
        result = sync._upload_document_to_core(PAYLOAD, b"%PDF fake")

    assert result.status == "failed"
    assert result.attempts == 3
    assert len(bodies) == 3
    assert _no_core_sync_backoff == [0.5, 1.5]
    assert result.error
    assert "attempt=3/3" in caplog.text


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (TimeoutError("timed out"), "timeout"),
        (urllib.error.URLError(socket.timeout("timed out")), "timeout"),
        (_http(400), "failed"),
        (_http(401), "failed"),
        (_http(422), "failed"),
        (_http(500), "failed"),
    ],
)
def test_timeout_and_non_transient_http_are_not_retried(
    sync, monkeypatch, _no_core_sync_backoff, error, status
) -> None:
    bodies = _script(monkeypatch, sync, [error, _Response()])

    result = sync._upload_document_to_core(PAYLOAD, b"%PDF fake")

    assert result.status == status
    assert result.attempts == 1
    assert len(bodies) == 1
    assert _no_core_sync_backoff == []


def test_409_after_a_retry_is_still_a_duplicate(sync, monkeypatch) -> None:
    conflict = urllib.error.HTTPError(
        URL, 409, "Conflict", hdrs=None, fp=io.BytesIO(b'{"detail": "duplicado"}')
    )
    _script(monkeypatch, sync, [_http(503), conflict])

    with pytest.raises(sync.DuplicateDocumentError, match="duplicado"):
        sync._upload_document_to_core(PAYLOAD, b"%PDF fake")


# -- marcador de pendência -------------------------------------------------


class _Storage:
    def __init__(self, fail_marker: bool = False) -> None:
        self.objects: dict[str, bytes] = {}
        self.fail_marker = fail_marker

    def put_bytes(self, key, content):  # noqa: ANN001
        from docuparse_storage.base import StoredObject

        if self.fail_marker and key.endswith("pending-core-sync.json"):
            raise RuntimeError("storage down")
        self.objects[key] = content
        return StoredObject(
            uri=f"local://{key}", size_bytes=len(content), sha256="0" * 64, key=key
        )

    def delete(self, uri_or_key):  # noqa: ANN001
        self.objects.pop(uri_or_key, None)


class _Bus:
    def __init__(self) -> None:
        self.published: list = []

    def publish(self, stream, payload):  # noqa: ANN001
        self.published.append((stream, payload))


@pytest.fixture
def ingest(sync, monkeypatch):
    storage = _Storage()
    bus = _Bus()
    monkeypatch.setattr(sync, "get_storage", lambda *a, **k: storage)
    monkeypatch.setattr(sync, "event_bus_from_env", lambda *a, **k: bus)

    def run(**kwargs):
        return sync.ingest_document(
            tenant_id="ignored",
            tenant_slug="demo",
            channel="manual",
            filename="fixture.pdf",
            content_type="application/pdf",
            content=b"%PDF fake",
            **kwargs,
        )

    return run, storage, bus


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (TimeoutError("timed out"), "timeout"),
        (_http(500), "failed"),
    ],
)
def test_marker_holds_what_the_replay_needs(
    sync, ingest, monkeypatch, error, status
) -> None:
    run, storage, bus = ingest
    _script(monkeypatch, sync, [error])

    result = run(skip_auto_process=True)

    doc_id = result["document_id"]
    key = f"documents/demo/{doc_id}/pending-core-sync.json"
    assert set(storage.objects) == {f"documents/demo/{doc_id}/original", key}
    marker = json.loads(storage.objects[key])
    assert marker["event"] == bus.published[0][1]
    assert marker["event"]["event_id"] == result["event_id"]
    assert marker["tenant_slug"] == "demo"
    assert marker["skip_auto_process"] is True
    assert marker["core_sync_status"] == status
    assert marker["error"]
    assert marker["attempts"] == 1
    assert marker["created_at"]
    assert result["core_sync_status"] == status


@pytest.mark.parametrize("outcome", ["ok", "disabled"])
def test_no_marker_when_the_core_answers_or_sync_is_off(
    sync, ingest, monkeypatch, outcome
) -> None:
    run, storage, _bus = ingest
    if outcome == "ok":
        _script(monkeypatch, sync, [_Response()])
    else:
        monkeypatch.setattr(sync.settings, "backend_core_document_received_url", "")

    run()

    assert not any(k.endswith("pending-core-sync.json") for k in storage.objects)


def test_marker_write_failure_logs_error_and_upload_still_answers(
    sync, ingest, monkeypatch, caplog
) -> None:
    run, storage, bus = ingest
    storage.fail_marker = True
    _script(monkeypatch, sync, [TimeoutError("timed out")])

    with caplog.at_level(logging.ERROR, logger=sync.logger.name):
        result = run()

    assert result["core_sync_status"] == "timeout"
    assert bus.published  # o evento sai do mesmo jeito
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errors
    assert "document_pending_core_sync_marker_failed" in errors[0].getMessage()
