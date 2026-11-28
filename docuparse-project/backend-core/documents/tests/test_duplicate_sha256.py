"""Duplicado por sha256 em `consume_document_received` (AR-33).

- Regras (mesmo conteúdo com outro nome, mesmo nome com outro conteúdo, sha256
  vazio): `TestCase` com tenant.
- Dois envios concorrentes do mesmo arquivo: `TransactionTestCase`, com duas
  threads e duas conexões. A segunda espera a trava consultiva da primeira e
  vê o documento depois do commit.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from unittest import mock
from uuid import uuid4

import pytest
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase
from tenants.models import Tenant

from documents.models import Document, DocumentEvent
from documents.services.event_consumers import (
    DuplicateDocumentError,
    consume_document_received,
)

SHA_A = "a" * 64
SHA_B = "b" * 64


def _payload(slug: str, *, filename: str, sha256: str | None) -> dict:
    document_id = uuid4()
    return {
        "event_id": str(uuid4()),
        "event_type": "document.received",
        "event_version": "v1",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "tenant_id": slug,
        "document_id": str(document_id),
        "correlation_id": str(uuid4()),
        "source": "backend-com",
        "data": {
            "channel": "manual",
            "received_at": datetime.now(timezone.utc).isoformat(),
            "sender": "operator@example.test",
            "file": {
                "uri": f"local://documents/{slug}/{document_id}/original",
                "content_type": "application/pdf",
                "filename": filename,
                "size_bytes": 1024,
                "sha256": sha256,
            },
            "metadata": {},
        },
    }


class DuplicateRulesTests(TestCase):
    slug = "dup-rules"

    def setUp(self) -> None:
        self.tenant = Tenant.objects.create(slug=self.slug, name="Dup Rules")
        connection.set_tenant(self.tenant)

    def _send(self, *, filename: str, sha256: str | None) -> Document:
        return consume_document_received(
            _payload(self.slug, filename=filename, sha256=sha256)
        )

    def test_same_content_with_another_name_is_a_duplicate(self) -> None:
        self._send(filename="nota.pdf", sha256=SHA_A)
        with pytest.raises(DuplicateDocumentError) as exc:
            self._send(filename="copia.pdf", sha256=SHA_A)
        # A mensagem cita o documento que já existe.
        assert "nota.pdf" in str(exc.value)
        assert Document.objects.count() == 1

    def test_same_name_with_other_content_is_accepted(self) -> None:
        self._send(filename="nota.pdf", sha256=SHA_A)
        self._send(filename="nota.pdf", sha256=SHA_B)
        assert Document.objects.count() == 2

    def test_rejected_document_still_counts_as_duplicate(self) -> None:
        first = self._send(filename="nota.pdf", sha256=SHA_A)
        first.transition_to(Document.Status.REJECTED)
        with pytest.raises(DuplicateDocumentError):
            self._send(filename="outra.pdf", sha256=SHA_A)

    def test_missing_sha256_falls_back_to_the_filename(self) -> None:
        # O contrato aceita sha256 ausente (None), não string vazia.
        self._send(filename="nota.pdf", sha256=None)
        with pytest.raises(DuplicateDocumentError):
            self._send(filename="nota.pdf", sha256=None)
        self._send(filename="outra.pdf", sha256=None)
        assert Document.objects.count() == 2

    def test_repeated_event_returns_the_same_document(self) -> None:
        payload = _payload(self.slug, filename="nota.pdf", sha256=SHA_A)
        first = consume_document_received(payload)
        again = consume_document_received(payload)
        assert first.id == again.id

    def test_repeated_event_that_loses_the_insert_race_is_idempotent(self) -> None:
        # AR-36: o segundo envio não viu o evento na busca (o primeiro ainda não
        # tinha commitado) e bate no índice único. Ele relê o evento e devolve
        # o mesmo documento, sem abortar a transação de quem chama.
        payload = _payload(self.slug, filename="nota.pdf", sha256=SHA_A)
        first = consume_document_received(payload)
        missed = mock.Mock()
        missed.first.return_value = None
        with mock.patch.object(DocumentEvent.objects, "filter", return_value=missed):
            again = consume_document_received(payload)
        assert again.id == first.id
        assert DocumentEvent.objects.filter(event_id=payload["event_id"]).count() == 1
        assert Document.objects.count() == 1


class ConcurrentDuplicateTests(TransactionTestCase):
    slug = "dup-concurrent"
    hold_seconds = 0.5

    def setUp(self) -> None:
        self.tenant = Tenant.objects.create(slug=self.slug, name="Dup Concurrent")

    def tearDown(self) -> None:
        connection.set_schema_to_public()
        self.tenant.delete(force_drop=True)

    def _in_thread(self, fn, results: dict, key: str) -> threading.Thread:
        def target() -> None:
            try:
                connection.set_tenant(self.tenant)
                results[key] = fn()
            except Exception as exc:  # noqa: BLE001 - o teste confere o tipo
                results[key] = exc
            finally:
                connection.close()

        thread = threading.Thread(target=target)
        thread.start()
        return thread

    def test_concurrent_uploads_of_the_same_file_create_one_document(self) -> None:
        first_consumed = threading.Event()
        results: dict = {}

        def first() -> Document:
            # Segura a transação aberta (com a trava) depois do consume, como a
            # view faz enquanto enfileira o OCR.
            with transaction.atomic():
                document = consume_document_received(
                    _payload(self.slug, filename="nota.pdf", sha256=SHA_A)
                )
                first_consumed.set()
                time.sleep(self.hold_seconds)
            return document

        def second() -> float:
            assert first_consumed.wait(5)
            started = time.monotonic()
            try:
                with transaction.atomic():
                    consume_document_received(
                        _payload(self.slug, filename="copia.pdf", sha256=SHA_A)
                    )
            finally:
                results["second_waited"] = time.monotonic() - started
            return 0.0

        threads = [
            self._in_thread(first, results, "first"),
            self._in_thread(second, results, "second"),
        ]
        for thread in threads:
            thread.join(10)

        assert isinstance(results["first"], Document)
        assert isinstance(results["second"], DuplicateDocumentError)
        # A segunda esperou a primeira commitar (trava consultiva), em vez de
        # não ver o documento ainda não commitado e criar outro.
        assert results["second_waited"] >= self.hold_seconds * 0.8

        connection.set_tenant(self.tenant)
        assert Document.objects.filter(sha256=SHA_A).count() == 1

    def test_different_files_do_not_wait_for_each_other(self) -> None:
        first_consumed = threading.Event()
        results: dict = {}

        def first() -> Document:
            with transaction.atomic():
                document = consume_document_received(
                    _payload(self.slug, filename="a.pdf", sha256=SHA_A)
                )
                first_consumed.set()
                time.sleep(self.hold_seconds)
            return document

        def second() -> float:
            assert first_consumed.wait(5)
            started = time.monotonic()
            with transaction.atomic():
                consume_document_received(
                    _payload(self.slug, filename="b.pdf", sha256=SHA_B)
                )
            return time.monotonic() - started

        threads = [
            self._in_thread(first, results, "first"),
            self._in_thread(second, results, "second"),
        ]
        for thread in threads:
            thread.join(10)

        assert isinstance(results["first"], Document)
        assert isinstance(results["second"], float)
        assert results["second"] < self.hold_seconds * 0.8

        connection.set_tenant(self.tenant)
        assert Document.objects.count() == 2
