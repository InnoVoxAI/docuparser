"""AR-62: o com manda o evento e os bytes ao core, que grava o original e cria o
documento numa transação (`POST /api/ocr/events/document-upload`)."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse
from docuparse_storage import document_original_key, get_storage
from jobqueue.models import ProcessingJob
from rest_framework.test import APIClient
from tenants.models import Tenant

from documents.models import Document

TOKEN = "svc-upload-token"
CONTENT = b"%PDF-1.4 arquivo do AR-62"


@override_settings(
    DOCUPARSE_INTERNAL_SERVICE_TOKEN=TOKEN, DOCUPARSE_AUTO_PROCESS_OCR=True
)
class DocumentUploadEventTests(TestCase):
    def setUp(self) -> None:
        # Slug único por teste: o schema criado pelo Tenant.save() sobrevive ao
        # rollback do TestCase (ver test_document_delete_cleanup.py).
        self.tenant = Tenant.objects.create(
            slug=f"t-up-{uuid.uuid4().hex[:8]}", name="Tenant Upload"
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
        self.client = APIClient()
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {TOKEN}", HTTP_X_TENANT=self.tenant.slug
        )

    # -- helpers -------------------------------------------------------------

    def _event(self, document_id: uuid.UUID, content: bytes = CONTENT, **file):
        return {
            "event_id": str(uuid.uuid4()),
            "event_type": "document.received",
            "event_version": "v1",
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "tenant_id": self.tenant.slug,
            "document_id": str(document_id),
            "correlation_id": str(uuid.uuid4()),
            "source": "backend-com",
            "data": {
                "channel": "email",
                "received_at": datetime.now(timezone.utc).isoformat(),
                "sender": "fornecedor@example.test",
                "file": {
                    # O com manda só a chave; o core troca pela URI gravada.
                    "uri": document_original_key(self.tenant.slug, str(document_id)),
                    "content_type": "application/pdf",
                    "filename": "nota.pdf",
                    "size_bytes": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                    **file,
                },
                "metadata": {},
            },
        }

    def _post(self, event: dict, content: bytes = CONTENT, query: str = ""):
        return self.client.post(
            reverse("document-upload-event") + query,
            {
                "event": json.dumps(event),
                "file": SimpleUploadedFile("nota.pdf", content, "application/pdf"),
            },
            format="multipart",
        )

    def _original_key(self, document_id: uuid.UUID) -> str:
        return document_original_key(self.tenant.slug, str(document_id))

    # -- testes --------------------------------------------------------------

    def test_creates_document_stores_original_and_enqueues_ocr(self) -> None:
        document_id = uuid.uuid4()

        response = self._post(self._event(document_id))

        assert response.status_code == 201, response.content
        document = Document.objects.get(id=document_id)
        assert document.original_filename == "nota.pdf"
        assert document.sha256 == hashlib.sha256(CONTENT).hexdigest()
        assert response.json()["file_uri"] == document.file_uri
        assert document.file_uri.endswith(self._original_key(document_id))
        assert self.storage.get_bytes(document.file_uri) == CONTENT
        assert ProcessingJob.objects.filter(
            document_id=document_id, step=ProcessingJob.Step.OCR
        ).exists()

    def test_skip_auto_process_does_not_enqueue(self) -> None:
        document_id = uuid.uuid4()

        response = self._post(self._event(document_id), query="?skip_auto_process=true")

        assert response.status_code == 201
        assert not ProcessingJob.objects.filter(document_id=document_id).exists()

    def test_retry_with_same_document_id_returns_existing(self) -> None:
        document_id = uuid.uuid4()
        event = self._event(document_id)
        assert self._post(event).status_code == 201

        again = self._post(event)

        assert again.status_code == 200
        assert again.json()["id"] == str(document_id)
        assert Document.objects.filter(id=document_id).count() == 1

    def test_duplicate_content_is_409_and_leaves_no_orphan(self) -> None:
        assert self._post(self._event(uuid.uuid4())).status_code == 201
        second_id = uuid.uuid4()

        response = self._post(self._event(second_id))

        assert response.status_code == 409
        assert not Document.objects.filter(id=second_id).exists()
        assert not self.storage.exists(self._original_key(second_id))

    def test_sha256_mismatch_is_400_and_writes_nothing(self) -> None:
        document_id = uuid.uuid4()

        response = self._post(self._event(document_id, sha256="0" * 64))

        assert response.status_code == 400
        assert not Document.objects.filter(id=document_id).exists()
        assert not self.storage.exists(self._original_key(document_id))

    def test_tenant_mismatch_is_400(self) -> None:
        document_id = uuid.uuid4()
        event = self._event(document_id)
        event["tenant_id"] = "outro-tenant"

        response = self._post(event)

        assert response.status_code == 400
        assert not self.storage.exists(self._original_key(document_id))

    def test_missing_file_is_400(self) -> None:
        response = self.client.post(
            reverse("document-upload-event"),
            {"event": json.dumps(self._event(uuid.uuid4()))},
            format="multipart",
        )

        assert response.status_code == 400

    def test_failure_after_storing_deletes_the_original(self) -> None:
        document_id = uuid.uuid4()
        with mock.patch(
            "documents.services.document_received.ingest_document_received",
            side_effect=RuntimeError("banco fora"),
        ):
            client = APIClient(raise_request_exception=False)
            client.credentials(
                HTTP_AUTHORIZATION=f"Bearer {TOKEN}", HTTP_X_TENANT=self.tenant.slug
            )
            response = client.post(
                reverse("document-upload-event"),
                {
                    "event": json.dumps(self._event(document_id)),
                    "file": SimpleUploadedFile("nota.pdf", CONTENT, "application/pdf"),
                },
                format="multipart",
            )

        assert response.status_code == 500
        assert not self.storage.exists(self._original_key(document_id))

    def test_wrong_token_is_401(self) -> None:
        self.client.credentials(
            HTTP_AUTHORIZATION="Bearer errado", HTTP_X_TENANT=self.tenant.slug
        )

        response = self._post(self._event(uuid.uuid4()))

        assert response.status_code == 401
