"""AR-97: falha superada por nova tentativa não deixa o documento "Erro"."""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

from django.db import connection
from django.test import TestCase
from django.utils import timezone
from orchestrator.models import OrchestrationRun, TaskExecution
from tenants.models import Tenant

from documents.models import Document
from documents.services.process_dashboard import (
    annotate_ordering_fields,
    build_process_stats,
    document_ids_matching_filter,
    document_ids_with_error,
)


class UnresolvedErrorTests(TestCase):
    def setUp(self) -> None:
        self.tenant = Tenant.objects.create(
            slug="tenant-dashboard-errors", name="Tenant Dashboard Errors"
        )
        connection.set_tenant(self.tenant)
        self.base_time = timezone.now() - timedelta(hours=1)

    def _document(self, status=Document.Status.ERP_INTEGRATION_REQUESTED) -> Document:
        return Document.objects.create(
            channel="manual",
            file_uri="local://placeholder",
            original_filename=f"{uuid4()}.pdf",
            content_type="application/pdf",
            size_bytes=10,
            status=status,
        )

    def _execution(self, document, task_name, status, minutes) -> TaskExecution:
        run = OrchestrationRun.objects.create(
            run_id=str(uuid4()),
            name="document_processing",
            document_id=document.id,
            started_at=self.base_time,
        )
        execution = TaskExecution.objects.create(
            orchestration_run=run,
            task_id=uuid4(),
            task_name=task_name,
            status=status,
        )
        # created_at é auto_now_add: a ordem das tentativas é fixada aqui.
        TaskExecution.objects.filter(id=execution.id).update(
            created_at=self.base_time + timedelta(minutes=minutes)
        )
        return execution

    def test_error_followed_by_successful_retry_is_not_an_error(self) -> None:
        resolved = self._document()
        self._execution(resolved, "ocr", TaskExecution.Status.OK, 0)
        self._execution(resolved, "extraction", TaskExecution.Status.ERROR, 1)
        self._execution(resolved, "extraction", TaskExecution.Status.OK, 2)

        still_failing = self._document(status=Document.Status.OCR_COMPLETED)
        self._execution(still_failing, "ocr", TaskExecution.Status.OK, 0)
        self._execution(still_failing, "extraction", TaskExecution.Status.OK, 1)
        self._execution(still_failing, "extraction", TaskExecution.Status.ERROR, 2)

        # Outra etapa que deu certo depois não apaga o erro da extração.
        other_step_after = self._document(status=Document.Status.OCR_COMPLETED)
        self._execution(other_step_after, "extraction", TaskExecution.Status.ERROR, 1)
        self._execution(other_step_after, "ocr", TaskExecution.Status.OK, 2)

        ids = [resolved.id, still_failing.id, other_step_after.id]
        expected = {still_failing.id, other_step_after.id}

        assert document_ids_with_error(ids) == expected
        assert document_ids_matching_filter(ids, "fail") == expected

        ranks = dict(
            annotate_ordering_fields(Document.objects.filter(id__in=ids)).values_list(
                "id", "_has_error_for_sort"
            )
        )
        assert ranks == {
            resolved.id: False,
            still_failing.id: True,
            other_step_after.id: True,
        }

        stats = build_process_stats()
        assert stats["by_status"]["erro"] == 2
        assert stats["by_status"]["aguardando_classificacao"] == 1

    def test_new_extraction_attempt_clears_previous_failure(self) -> None:
        from documents.services.ocr_processor import _record_extraction

        document = self._document(status=Document.Status.OCR_COMPLETED)
        document.metadata = {
            "extraction": {
                "state": "failed",
                "error": "Connection reset by peer",
                "error_type": "PermanentServiceError",
                "job_id": 54,
                "attempts": 1,
                "schema_id": "nf",
            }
        }
        document.save()

        _record_extraction(document, "running", schema_id="nf", trigger="manual")
        _record_extraction(document, "completed", schema_id="nf", trigger="manual")

        document.refresh_from_db()
        extraction = document.metadata["extraction"]
        assert extraction["state"] == "completed"
        assert extraction["schema_id"] == "nf"
        for stale_key in ("error", "error_type", "job_id", "attempts"):
            assert stale_key not in extraction

        _record_extraction(document, "failed", error="boom", error_type="X")
        document.refresh_from_db()
        assert document.metadata["extraction"]["error"] == "boom"
