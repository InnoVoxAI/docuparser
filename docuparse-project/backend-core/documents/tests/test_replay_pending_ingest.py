"""AR-61: `replay_pending_ingest` importa os uploads cujo aviso do com ao core falhou.

O com grava `documents/{slug}/{id}/pending-core-sync.json` (AR-60); o replay cria
o documento pelo mesmo caminho do handler HTTP, ou só apaga o marcador quando o
documento já existe, ou apaga original e marcador quando é duplicado.
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from io import StringIO
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, override_settings
from docuparse_storage import get_storage
from jobqueue.models import ProcessingJob
from tenants.models import Tenant

from documents.models import Document
from documents.services.document_received import replay_pending_ingest

OLDER_THAN = timedelta(minutes=5)


@override_settings(DOCUPARSE_AUTO_PROCESS_OCR=True)
class ReplayPendingIngestTests(TestCase):
    def setUp(self) -> None:
        # Slug único por teste: o schema criado pelo Tenant.save() sobrevive ao
        # rollback do TestCase (ver test_document_delete_cleanup.py).
        self.tenant = Tenant.objects.create(
            slug=f"t-rep-{uuid.uuid4().hex[:8]}", name="Tenant Replay"
        )
        connection.set_tenant(self.tenant)
        self._tmp = tempfile.TemporaryDirectory()
        env = mock.patch.dict(
            os.environ,
            {
                "DOCUPARSE_STORAGE_BACKEND": "local",
                "DOCUPARSE_LOCAL_STORAGE_DIR": self._tmp.name,
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self._tmp.cleanup)
        self.storage = get_storage()

    # -- helpers -------------------------------------------------------------

    def _upload(
        self,
        *,
        age: timedelta = timedelta(minutes=10),
        skip_auto_process: bool = False,
        sha256: str | None = None,
    ) -> tuple[str, str, str]:
        """Original + marcador como o com deixa num `timeout`. Devolve
        (document_id, uri do original, key do marcador)."""
        document_id = str(uuid.uuid4())
        base = f"documents/{self.tenant.slug}/{document_id}"
        original = self.storage.put_bytes(f"{base}/original", b"%PDF fake")
        now = datetime.now(timezone.utc).isoformat()
        event = {
            "event_id": str(uuid.uuid4()),
            "event_type": "document.received",
            "event_version": "v1",
            "occurred_at": now,
            "tenant_id": self.tenant.slug,
            "document_id": document_id,
            "correlation_id": str(uuid.uuid4()),
            "source": "backend-com",
            "data": {
                "channel": "manual",
                "received_at": now,
                "sender": None,
                "source_thread_id": "",
                "file": {
                    "uri": original.uri,
                    "content_type": "application/pdf",
                    "filename": f"{document_id}.pdf",
                    "size_bytes": original.size_bytes,
                    "sha256": sha256 or uuid.uuid4().hex * 2,
                },
                "metadata": {},
            },
        }
        marker_key = f"{base}/pending-core-sync.json"
        self.storage.put_bytes(
            marker_key,
            json.dumps(
                {
                    "version": 1,
                    "event": event,
                    "tenant_slug": self.tenant.slug,
                    "skip_auto_process": skip_auto_process,
                    "core_sync_status": "timeout",
                    "error": "TimeoutError: timed out",
                    "attempts": 1,
                    "created_at": (datetime.now(timezone.utc) - age).isoformat(),
                }
            ).encode(),
        )
        return document_id, original.uri, marker_key

    def _replay(self, **kwargs):
        return replay_pending_ingest(
            self.storage, self.tenant.slug, older_than=OLDER_THAN, **kwargs
        )

    def _ocr_jobs(self, document_id: str) -> list[ProcessingJob]:
        return list(
            ProcessingJob.objects.filter(
                document_id=document_id, step=ProcessingJob.Step.OCR
            )
        )

    # -- casos ---------------------------------------------------------------

    def test_missing_document_is_created_with_the_ocr_job(self) -> None:
        document_id, original_uri, marker_key = self._upload()

        result = self._replay()

        assert result.imported == [document_id]
        document = Document.objects.get(id=document_id)
        assert document.file_uri == original_uri
        assert len(self._ocr_jobs(document_id)) == 1
        assert self.storage.exists(marker_key) is False
        assert self.storage.exists(original_uri) is True

    def test_skip_auto_process_is_respected(self) -> None:
        document_id, _uri, marker_key = self._upload(skip_auto_process=True)

        result = self._replay()

        assert result.imported == [document_id]
        assert Document.objects.filter(id=document_id).exists()
        assert self._ocr_jobs(document_id) == []
        assert self.storage.exists(marker_key) is False

    def test_existing_document_only_loses_the_marker(self) -> None:
        document_id, original_uri, marker_key = self._upload()
        Document.objects.create(id=document_id, channel="manual", file_uri=original_uri)

        result = self._replay()

        assert result.already_present == [document_id]
        assert Document.objects.filter(id=document_id).count() == 1
        assert self._ocr_jobs(document_id) == []
        assert self.storage.exists(marker_key) is False
        assert self.storage.exists(original_uri) is True

    def test_duplicate_deletes_original_and_marker(self) -> None:
        sha = "a" * 64
        Document.objects.create(
            channel="manual",
            file_uri="local://documents/x/original",
            original_filename="primeiro.pdf",
            sha256=sha,
        )
        document_id, original_uri, marker_key = self._upload(sha256=sha)

        result = self._replay()

        assert result.duplicates == [document_id]
        assert not Document.objects.filter(id=document_id).exists()
        assert self.storage.exists(original_uri) is False
        assert self.storage.exists(marker_key) is False

    def test_recent_marker_is_left_alone(self) -> None:
        document_id, _uri, marker_key = self._upload(age=timedelta(minutes=1))

        result = self._replay()

        assert result.too_recent == [document_id]
        assert not Document.objects.filter(id=document_id).exists()
        assert self.storage.exists(marker_key) is True

    def test_dry_run_changes_nothing(self) -> None:
        document_id, _uri, marker_key = self._upload()

        result = self._replay(dry_run=True)

        assert result.imported == [document_id]
        assert not Document.objects.filter(id=document_id).exists()
        assert self.storage.exists(marker_key) is True

    def test_command_runs_per_tenant_and_fails_on_a_bad_marker(self) -> None:
        document_id, _uri, marker_key = self._upload()
        bad_key = f"documents/{self.tenant.slug}/{uuid.uuid4()}/pending-core-sync.json"
        self.storage.put_bytes(bad_key, b"not json")

        out = StringIO()
        with pytest.raises(CommandError, match=self.tenant.slug):
            call_command(
                "replay_pending_ingest", "--tenant", self.tenant.slug, stdout=out
            )

        assert "1 importado(s)" in out.getvalue()
        assert "1 erro(s)" in out.getvalue()
        assert Document.objects.filter(id=document_id).exists()
        assert self.storage.exists(marker_key) is False
        assert self.storage.exists(bad_key) is True  # fica para alguém olhar

    def test_command_ignores_other_tenants_markers(self) -> None:
        other_id = str(uuid.uuid4())
        other_marker = f"documents/outro-tenant/{other_id}/pending-core-sync.json"
        self.storage.put_bytes(other_marker, b"{}")

        out = StringIO()
        call_command("replay_pending_ingest", "--tenant", self.tenant.slug, stdout=out)

        assert "0 importado(s)" in out.getvalue()
        assert self.storage.exists(other_marker) is True
