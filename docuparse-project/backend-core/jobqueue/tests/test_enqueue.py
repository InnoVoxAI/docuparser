"""Rotas que enfileiram (AR-31; desde o AR-34, o único modo).

- document-received: documento e job `ocr` no mesmo commit; rollback forçado
  não deixa nenhum dos dois; evento repetido não duplica o job.
- retry de etapa e reprocess de OCR: 202 com o `job_id`; 409 com job ativo.

O ERP pela fila está em `documents/tests/test_erp_flow.py` (QueueModeTests).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from documents.models import Document, DocumentEvent
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken
from tenants.models import Tenant, UserProfile
from users.models import Permission, Role

from jobqueue.models import ProcessingJob
from jobqueue.services import enqueue

Step = ProcessingJob.Step
Status = ProcessingJob.Status


class _RoutesTestCase(TestCase):
    slug = "jq-routes"

    def setUp(self) -> None:
        self.client = APIClient()
        self.tenant = Tenant.objects.create(slug=self.slug, name="JQ Routes")
        connection.set_tenant(self.tenant)
        self.user = get_user_model().objects.create_user(
            username="operator", password="test"
        )
        role = Role.objects.create(name="Operador")
        role.permissions.set(
            [Permission.objects.create(code="operations.access", description="Ops")]
        )
        UserProfile.objects.create(user=self.user, tenant=self.tenant, role_ref=role)
        token = RefreshToken.for_user(self.user)
        token["tenant"] = self.tenant.slug
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")

    def _document(self, **fields) -> Document:
        defaults = {
            "channel": "manual",
            "file_uri": "local://placeholder",
            "original_filename": f"{uuid.uuid4()}.pdf",
            "status": Document.Status.RECEIVED,
        }
        defaults.update(fields)
        return Document.objects.create(**defaults)

    def _jobs(self, **filters) -> list[ProcessingJob]:
        return list(
            ProcessingJob.objects.filter(
                tenant_schema=self.tenant.schema_name, **filters
            )
        )

    def _enqueue(self, document, step) -> ProcessingJob:
        job, created = enqueue(document, step)
        assert created
        return job


class DocumentReceivedTests(_RoutesTestCase):
    def _event(self, *, event_id=None, document_id=None, filename="novo.pdf") -> dict:
        now = datetime.now(timezone.utc).isoformat()
        return {
            "event_id": str(event_id or uuid.uuid4()),
            "event_type": "document.received",
            "event_version": "v1",
            "occurred_at": now,
            "tenant_id": self.tenant.slug,
            "document_id": str(document_id or uuid.uuid4()),
            "correlation_id": str(uuid.uuid4()),
            "source": "backend-com",
            "data": {
                "channel": "manual",
                "received_at": now,
                "sender": "operator@example.test",
                "file": {
                    "uri": f"local://documents/{self.slug}/x/original",
                    "content_type": "application/pdf",
                    "filename": filename,
                    "size_bytes": 123,
                },
                "metadata": {},
            },
        }

    def _post(self, event: dict, query: str = ""):
        return self.client.post(
            reverse("document-received-event") + query, event, format="json"
        )

    def test_creates_document_and_one_ocr_job(self) -> None:
        event = self._event()
        response = self._post(event)

        assert response.status_code == 201, response.content
        document = Document.objects.get(id=event["document_id"])
        [job] = self._jobs()
        assert job.document_id == document.id
        assert job.step == Step.OCR
        assert job.status == Status.QUEUED
        assert job.triggered_by == "document.received"
        assert job.max_attempts == 5

    def test_repeated_event_does_not_duplicate_the_job(self) -> None:
        event = self._event()
        first = self._post(event)
        second = self._post(event)

        assert first.status_code == 201 and second.status_code == 201
        assert Document.objects.filter(id=event["document_id"]).count() == 1
        assert len(self._jobs()) == 1

    def test_forced_rollback_leaves_neither_document_nor_job(self) -> None:
        event = self._event()
        with (
            patch(
                "documents.services.document_received.enqueue",
                side_effect=RuntimeError("boom"),
            ),
            pytest.raises(RuntimeError),
        ):
            self._post(event)

        assert not Document.objects.filter(id=event["document_id"]).exists()
        assert not DocumentEvent.objects.filter(event_id=event["event_id"]).exists()
        assert self._jobs() == []

    def test_skip_auto_process_creates_no_job(self) -> None:
        event = self._event()
        response = self._post(event, "?skip_auto_process=1")
        assert response.status_code == 201
        assert self._jobs() == []

    def test_duplicate_filename_is_409_and_creates_no_job(self) -> None:
        self._document(original_filename="repetido.pdf")
        response = self._post(self._event(filename="repetido.pdf"))
        assert response.status_code == 409
        assert self._jobs() == []


class RetryStepTests(_RoutesTestCase):
    def _retry(self, document, step):
        return self.client.post(
            reverse("document-retry-step", args=[document.id, step])
        )

    def test_enqueues_and_answers_202_with_the_job(self) -> None:
        document = self._document()
        response = self._retry(document, "extraction")

        assert response.status_code == 202, response.content
        [job] = self._jobs()
        assert response.json() == {
            "job_id": job.id,
            "status": "queued",
            "step": "extraction",
            "document_id": str(document.id),
        }
        assert job.step == Step.EXTRACTION
        assert job.triggered_by == "operator"
        # AR-33: o retry força a etapa, mesmo com o resultado já gravado.
        assert job.payload == {"run_name": "retry_extraction", "force": True}

    def test_second_retry_of_the_same_step_is_409_with_the_active_job(self) -> None:
        document = self._document()
        first = self._retry(document, "ocr")
        second = self._retry(document, "ocr")

        assert first.status_code == 202
        assert second.status_code == 409
        assert second.json()["job_id"] == first.json()["job_id"]
        assert second.json()["detail"].startswith("Já existe uma execução")
        assert len(self._jobs()) == 1

    def test_retry_is_409_while_another_processing_step_is_active(self) -> None:
        document = self._document()
        ocr_job = self._enqueue(document, Step.OCR)

        response = self._retry(document, "extraction")

        assert response.status_code == 409
        assert response.json()["job_id"] == ocr_job.id
        assert self._jobs(step=Step.EXTRACTION) == []

    def test_a_finished_job_does_not_block_the_retry(self) -> None:
        document = self._document()
        old = self._enqueue(document, Step.OCR)
        ProcessingJob.objects.filter(id=old.id).update(status=Status.FAILED)

        response = self._retry(document, "ocr")

        assert response.status_code == 202
        assert response.json()["job_id"] != old.id

    def test_running_erp_dispatch_does_not_block_the_retry(self) -> None:
        document = self._document()
        self._enqueue(document, Step.ERP_DISPATCH)
        assert self._retry(document, "extraction").status_code == 202

    def test_non_retryable_step_is_400(self) -> None:
        document = self._document()
        response = self._retry(document, "validation_decision")
        assert response.status_code == 400
        assert self._jobs() == []


class ReprocessOcrTests(_RoutesTestCase):
    def _reprocess(self, document):
        return self.client.post(reverse("document-reprocess-ocr", args=[document.id]))

    def test_rejected_document_goes_back_to_received_and_enqueues_forced_ocr(
        self,
    ) -> None:
        document = self._document(status=Document.Status.REJECTED)
        response = self._reprocess(document)

        assert response.status_code == 202, response.content
        [job] = self._jobs()
        assert response.json()["job_id"] == job.id
        assert response.json()["step"] == "ocr"
        assert job.payload == {"force": True}
        assert job.triggered_by == "reprocess_ocr"
        document.refresh_from_db()
        assert document.status == Document.Status.RECEIVED

    def test_active_job_is_409_and_the_transition_is_rolled_back(self) -> None:
        document = self._document(status=Document.Status.REJECTED)
        active = self._enqueue(document, Step.EXTRACTION)

        response = self._reprocess(document)

        assert response.status_code == 409
        assert response.json()["job_id"] == active.id
        document.refresh_from_db()
        assert document.status == Document.Status.REJECTED
        assert self._jobs(step=Step.OCR) == []
