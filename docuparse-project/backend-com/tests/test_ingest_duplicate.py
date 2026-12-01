"""AR-66: o com só publica `document.received` depois do core, e no 409 de duplicado
não publica nada. Desde o AR-62 o com não grava o original antes do core, então
no 409 não há o que apagar."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest


class _Storage:
    def __init__(self, fail_delete: bool = False) -> None:
        self.objects: dict[str, bytes] = {}
        self.fail_delete = fail_delete

    def put_bytes(self, key, content):  # noqa: ANN001
        from docuparse_storage.base import StoredObject

        uri = f"local://{key}"
        self.objects[uri] = content
        return StoredObject(uri=uri, size_bytes=len(content), sha256="0" * 64, key=key)

    def delete(self, uri_or_key):  # noqa: ANN001
        if self.fail_delete:
            raise RuntimeError("storage down")
        self.objects.pop(uri_or_key, None)


class _Bus:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls
        self.published: list[tuple[str, dict]] = []

    def publish(self, stream, payload):  # noqa: ANN001
        self.calls.append("publish")
        self.published.append((stream, payload))


@pytest.fixture
def ingest(monkeypatch):
    from services import document_ingest

    calls: list[str] = []
    storage = _Storage()
    bus = _Bus(calls)
    monkeypatch.setattr(document_ingest, "get_storage", lambda *a, **k: storage)
    monkeypatch.setattr(document_ingest, "event_bus_from_env", lambda *a, **k: bus)
    monkeypatch.setattr(
        document_ingest.settings,
        "backend_core_document_received_url",
        "http://core.test/api/ocr/events/document-received",
    )

    def run():
        return document_ingest.ingest_document(
            tenant_id="tenant-demo",
            channel="manual",
            filename="fixture.pdf",
            content_type="application/pdf",
            content=b"%PDF fake",
        )

    return document_ingest, run, calls, storage, bus


def _http_409(*args, **kwargs):  # noqa: ANN002, ANN003
    body = json.dumps({"detail": "Documento duplicado (sha256)."}).encode()
    raise urllib.error.HTTPError(
        "http://core.test", 409, "Conflict", hdrs=None, fp=io.BytesIO(body)
    )


def test_duplicate_publishes_nothing_and_writes_nothing(ingest, monkeypatch) -> None:
    document_ingest, run, _calls, storage, bus = ingest
    monkeypatch.setattr(document_ingest.urllib.request, "urlopen", _http_409)

    with pytest.raises(document_ingest.DuplicateDocumentError, match="duplicado"):
        run()

    assert bus.published == []
    assert storage.objects == {}


def test_duplicate_still_raises_when_the_delete_fails(ingest, monkeypatch) -> None:
    document_ingest, run, _calls, storage, bus = ingest
    storage.fail_delete = True
    monkeypatch.setattr(document_ingest.urllib.request, "urlopen", _http_409)

    with pytest.raises(document_ingest.DuplicateDocumentError):
        run()

    assert bus.published == []


@pytest.mark.parametrize("status", ["synced:201", "timeout", "failed", "disabled"])
def test_event_is_published_after_the_core_answers(ingest, monkeypatch, status) -> None:
    document_ingest, run, calls, storage, bus = ingest

    def fake_sync(event_payload, content, **kwargs):  # noqa: ANN001, ANN003
        calls.append("core")
        return document_ingest.CoreSyncResult(
            status, "boom" if "synced" not in status else "", 1
        )

    monkeypatch.setattr(document_ingest, "_upload_document_to_core", fake_sync)

    result = run()

    assert calls == ["core", "publish"]
    assert bus.published[0][0] == "document.received"
    assert result["core_sync_status"] == status
    # AR-62: com o core respondendo, o com não grava nada (o core grava). Sem core
    # ligado, só o original. Em timeout/failed, original e marcador (AR-60).
    expected = {"synced:201": 0, "disabled": 1, "timeout": 2, "failed": 2}[status]
    assert len(storage.objects) == expected
