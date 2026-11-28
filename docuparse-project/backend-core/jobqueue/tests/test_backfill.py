"""Backfill `enqueue_pending_documents` (AR-34)."""

from __future__ import annotations

from datetime import timedelta
from io import StringIO
from unittest import mock
from uuid import uuid4

import pytest
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TestCase
from django.utils import timezone
from documents.models import Document, ExtractionResult
from orchestrator.models import OrchestrationRun
from tenants.models import Tenant

from jobqueue.backfill import TRIGGERED_BY, enqueue_pending
from jobqueue.models import ProcessingJob
from jobqueue.services import enqueue

Step = ProcessingJob.Step
DocStatus = Document.Status


class TestBackfillBase(TestCase):
    slug = "jq-backfill"

    def setUp(self) -> None:
        self.tenant = Tenant.objects.create(slug=self.slug, name="JQ Backfill")
        connection.set_tenant(self.tenant)

    def _document(self, **fields) -> Document:
        defaults = {
            "channel": "manual",
            "file_uri": f"local://documents/{self.slug}/{uuid4()}/original",
            "original_filename": f"{uuid4()}.pdf",
        }
        defaults.update(fields)
        return Document.objects.create(**defaults)

    def _jobs(self, step: str | None = None) -> list[ProcessingJob]:
        jobs = ProcessingJob.objects.filter(tenant_schema=self.tenant.schema_name)
        if step:
            jobs = jobs.filter(step=step)
        return list(jobs.order_by("id"))

    def _run(self, **started_ago) -> OrchestrationRun:
        return OrchestrationRun.objects.create(
            run_id=str(uuid4()),
            name="document_processing",
            status=OrchestrationRun.Status.RUNNING,
            started_at=timezone.now() - timedelta(**(started_ago or {"minutes": 30})),
        )


class TestEnqueuePending(TestBackfillBase):
    def test_received_without_text_gets_an_ocr_job_without_force(self) -> None:
        pending = self._document(status=DocStatus.RECEIVED)
        self._document(status=DocStatus.RECEIVED, raw_text_uri="s3://bucket/text")
        self._document(status=DocStatus.OCR_FAILED)

        result = enqueue_pending()

        [job] = self._jobs(Step.OCR)
        assert job.document_id == pending.id
        assert job.triggered_by == TRIGGERED_BY
        assert job.payload == {}  # sem force: a pré-checagem do AR-33 vale
        assert result.ocr_created == [str(pending.id)]

    def test_extraction_candidates(self) -> None:
        stuck = self._document(
            status=DocStatus.OCR_COMPLETED,
            metadata={"extraction": {"state": "running"}},
        )
        never = self._document(status=DocStatus.OCR_COMPLETED)
        # Não entram:
        with_result = self._document(status=DocStatus.OCR_COMPLETED)
        ExtractionResult.objects.create(
            document=with_result, schema_id="s", schema_version="v1"
        )
        self._document(
            status=DocStatus.OCR_COMPLETED,
            metadata={"extraction": {"state": "completed"}},
        )
        self._document(
            status=DocStatus.OCR_COMPLETED,
            metadata={"extraction": {"state": "failed"}},
        )
        self._document(
            status=DocStatus.APPROVED,
            metadata={"extraction": {"state": "running"}},
        )

        result = enqueue_pending()

        assert {job.document_id for job in self._jobs(Step.EXTRACTION)} == {
            stuck.id,
            never.id,
        }
        assert sorted(result.extraction_created) == sorted(
            [str(stuck.id), str(never.id)]
        )
        assert self._jobs(Step.OCR) == []

    def test_second_run_enqueues_nothing(self) -> None:
        self._document(status=DocStatus.RECEIVED)
        self._document(status=DocStatus.OCR_COMPLETED)

        first = enqueue_pending()
        second = enqueue_pending()

        assert len(first.ocr_created) == 1 and len(first.extraction_created) == 1
        assert second.ocr_created == [] and second.extraction_created == []
        assert len(second.ocr_existing) == 1 and len(second.extraction_existing) == 1
        assert len(self._jobs()) == 2

    def test_document_already_in_the_queue_is_reported_as_existing(self) -> None:
        document = self._document(status=DocStatus.RECEIVED)
        job, _ = enqueue(document, Step.OCR, triggered_by="document.received")

        result = enqueue_pending()

        assert result.ocr_existing == [str(document.id)]
        assert self._jobs() == [job]

    def test_closes_old_runs_without_an_active_job(self) -> None:
        orphan = self._run(minutes=30)
        recent = self._run(minutes=2)  # pode ser o OCR manual síncrono em curso
        with_job = self._run(minutes=30)
        document = self._document(status=DocStatus.OCR_COMPLETED)
        enqueue(document, Step.EXTRACTION, orchestration_run_id=with_job.run_id)

        result = enqueue_pending()

        assert result.closed_run_ids == [orphan.run_id]
        statuses = dict(OrchestrationRun.objects.values_list("run_id", "status"))
        assert statuses[orphan.run_id] == OrchestrationRun.Status.FAILED
        assert statuses[recent.run_id] == OrchestrationRun.Status.RUNNING
        assert statuses[with_job.run_id] == OrchestrationRun.Status.RUNNING

    def test_dry_run_changes_nothing(self) -> None:
        document = self._document(status=DocStatus.RECEIVED)
        run = self._run(minutes=30)

        result = enqueue_pending(dry_run=True)

        assert result.ocr_created == [str(document.id)]
        assert result.closed_run_ids == [run.run_id]
        assert self._jobs() == []
        run.refresh_from_db()
        assert run.status == OrchestrationRun.Status.RUNNING


class TestEnqueuePendingCommand(TestBackfillBase):
    def setUp(self) -> None:
        super().setUp()
        connection.set_schema_to_public()
        self.other = Tenant.objects.create(slug="jq-backfill-2", name="JQ Backfill 2")
        connection.set_tenant(self.tenant)
        self.mine = self._document(status=DocStatus.RECEIVED)
        connection.set_tenant(self.other)
        self.theirs = self._document(status=DocStatus.RECEIVED)
        connection.set_schema_to_public()

    def _call(self, *args) -> str:
        out = StringIO()
        call_command("enqueue_pending_documents", *args, stdout=out)
        return out.getvalue()

    def _job_tenants(self) -> set[str]:
        return set(
            ProcessingJob.objects.filter(
                document_id__in=[self.mine.id, self.theirs.id]
            ).values_list("tenant_schema", flat=True)
        )

    def test_all_active_tenants(self) -> None:
        output = self._call()
        assert self._job_tenants() == {
            self.tenant.schema_name,
            self.other.schema_name,
        }
        assert f"{self.slug}: 0 run(s) fechados, ocr 1 novo(s)" in output

    def test_twice_enqueues_once(self) -> None:
        self._call()
        output = self._call()
        assert ProcessingJob.objects.count() == 2
        assert "ocr 0 novo(s) / 1 já na fila" in output

    def test_single_tenant(self) -> None:
        self._call("--tenant", self.slug)
        assert self._job_tenants() == {self.tenant.schema_name}

    def test_unknown_tenant(self) -> None:
        with pytest.raises(CommandError, match="não existe"):
            self._call("--tenant", "ghost")

    def test_dry_run(self) -> None:
        output = self._call("--dry-run")
        assert output.startswith("[dry-run]")
        assert ProcessingJob.objects.count() == 0

    def test_failing_tenant_exits_1_and_the_others_still_run(self) -> None:
        from jobqueue import backfill

        real = backfill.enqueue_pending

        def flaky(**kwargs):
            if connection.schema_name == self.tenant.schema_name:
                raise RuntimeError("tenant quebrado")
            return real(**kwargs)

        with (
            mock.patch(
                "jobqueue.management.commands.enqueue_pending_documents.enqueue_pending",
                side_effect=flaky,
            ),
            pytest.raises(CommandError, match=self.slug),
        ):
            self._call()

        assert self._job_tenants() == {self.other.schema_name}
