"""Reaper: recuperação de jobs com heartbeat perdido (AR-34).

`TransactionTestCase` com tenant real (criado no `setUp` e derrubado no
`tearDown`, como em `documents/tests/test_duplicate_sha256.py`): o reaper abre
uma transação por job, compara o heartbeat com `clock_timestamp()` e usa
`SKIP LOCKED`, e o caso de concorrência precisa de uma segunda conexão.
"""

from __future__ import annotations

import threading
import time
from datetime import timedelta
from unittest import mock
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone
from documents.models import Document
from events import ERPIntegrationRequestedEvent
from orchestrator.models import OrchestrationRun
from tenants.models import Tenant

from jobqueue.dispatch import StepResult
from jobqueue.models import ProcessingJob
from jobqueue.reaper import HEARTBEAT_LOST, reap_expired
from jobqueue.services import enqueue
from jobqueue.tests.test_worker import _MidRng
from jobqueue.worker import ClaimedJob, Worker

Step = ProcessingJob.Step
Status = ProcessingJob.Status
DocStatus = Document.Status

LEASE = 120
LOCKED_BY = "dead-host:1:jobqueue-worker-1"


class TestReaper(TransactionTestCase):
    slug = "jq-reaper"

    def setUp(self) -> None:
        self.tenant = Tenant.objects.create(slug=self.slug, name="JQ Reaper")
        self.worker = Worker(alive_file=None, reaper_interval=None, rng=_MidRng())

    def tearDown(self) -> None:
        connection.set_schema_to_public()
        self.tenant.delete(force_drop=True)

    # --- helpers --------------------------------------------------------------

    def _in_tenant(self, fn):
        connection.set_tenant(self.tenant)
        try:
            return fn()
        finally:
            connection.set_schema_to_public()

    def _document(self, **fields) -> Document:
        defaults = {
            "channel": "manual",
            "file_uri": f"local://documents/{self.slug}/{uuid4()}/original",
            "original_filename": f"{uuid4()}.pdf",
        }
        defaults.update(fields)
        return self._in_tenant(lambda: Document.objects.create(**defaults))

    def _reload(self, document: Document) -> Document:
        return self._in_tenant(lambda: Document.objects.get(id=document.id))

    def _running_job(
        self,
        document: Document,
        step: str = Step.OCR,
        *,
        attempts: int | None = None,
        max_attempts: int | None = None,
        heartbeat_age: float = LEASE + 60,
        payload: dict | None = None,
        tenant_schema: str | None = None,
    ) -> ProcessingJob:
        """Job `running` de um worker morto: claim real e heartbeat envelhecido."""
        job, created = enqueue(
            document,
            step,
            payload=payload,
            tenant_schema=tenant_schema or self.tenant.schema_name,
        )
        assert created
        claimed = self.worker.claim_next(LOCKED_BY)
        assert claimed is not None and claimed.id == job.id
        updates = {"heartbeat_at": timezone.now() - timedelta(seconds=heartbeat_age)}
        if max_attempts is not None:
            updates["max_attempts"] = max_attempts
        if attempts is not None:
            updates["attempts"] = attempts
        ProcessingJob.objects.filter(id=job.id).update(**updates)
        return ProcessingJob.objects.get(id=job.id)

    def _open_run(self, job: ProcessingJob) -> None:
        self._in_tenant(
            lambda: OrchestrationRun.objects.create(
                run_id=job.orchestration_run_id,
                name="document_processing",
                status=OrchestrationRun.Status.RUNNING,
                document_id=job.document_id,
                started_at=timezone.now() - timedelta(minutes=5),
            )
        )

    def _run_status(self, job: ProcessingJob) -> str:
        return self._in_tenant(
            lambda: OrchestrationRun.objects.get(run_id=job.orchestration_run_id).status
        )

    def _reap(self, **kwargs):
        return reap_expired(lease_seconds=LEASE, rng=_MidRng(), **kwargs)

    # --- requeue --------------------------------------------------------------

    def test_expired_job_goes_back_to_queue_with_backoff_and_the_run_is_closed(
        self,
    ) -> None:
        document = self._document()
        job = self._running_job(document)
        self._open_run(job)

        before = timezone.now()
        report = self._reap()

        assert report.requeued == [job.id]
        assert report.failed == [] and report.errors == []
        job.refresh_from_db()
        assert job.status == Status.QUEUED
        assert job.attempts == 1
        assert job.locked_by == ""
        assert job.heartbeat_at is None
        assert job.last_error_type == HEARTBEAT_LOST
        assert LOCKED_BY in job.last_error_message
        # _MidRng: sem jitter, a primeira espera é 30 s.
        delay = (job.run_after - before).total_seconds()
        assert 29 <= delay <= 32
        assert self._run_status(job) == OrchestrationRun.Status.FAILED
        assert self._reload(document).status == DocStatus.RECEIVED

    def test_requeued_job_is_claimed_again_and_attempts_go_up(self) -> None:
        job = self._running_job(self._document())
        self._reap()
        ProcessingJob.objects.filter(id=job.id).update(run_after=timezone.now())

        claimed = self.worker.claim_next("alive-host:2:jobqueue-worker-1")

        assert claimed is not None and claimed.id == job.id
        assert claimed.attempts == 2
        # O mesmo run, que o próximo job reabre (resume).
        assert claimed.orchestration_run_id == job.orchestration_run_id

    def test_fresh_heartbeat_is_left_alone(self) -> None:
        job = self._running_job(self._document(), heartbeat_age=LEASE - 30)

        report = self._reap()

        assert report.total == 0
        job.refresh_from_db()
        assert job.status == Status.RUNNING
        assert job.locked_by == LOCKED_BY

    # --- falha definitiva ----------------------------------------------------

    def test_exhausted_ocr_job_fails_with_the_failure_effect(self) -> None:
        document = self._document()
        job = self._running_job(document, attempts=5)
        self._open_run(job)

        report = self._reap()

        assert report.failed == [job.id]
        job.refresh_from_db()
        assert job.status == Status.FAILED
        assert job.finished_at is not None
        assert job.last_error_type == HEARTBEAT_LOST
        reloaded = self._reload(document)
        assert reloaded.status == DocStatus.OCR_FAILED
        error = reloaded.metadata["processing_error"]
        assert error["error_type"] == HEARTBEAT_LOST
        assert error["job_id"] == job.id
        assert error["attempts"] == 5
        assert self._run_status(job) == OrchestrationRun.Status.FAILED

    def test_exhausted_extraction_marks_state_failed_and_keeps_status(self) -> None:
        document = self._document(
            status=DocStatus.OCR_COMPLETED,
            metadata={"extraction": {"state": "running"}},
        )
        job = self._running_job(document, Step.EXTRACTION, attempts=5)

        self._reap()

        reloaded = self._reload(document)
        assert reloaded.status == DocStatus.OCR_COMPLETED
        assert reloaded.metadata["extraction"]["state"] == "failed"
        assert reloaded.metadata["extraction"]["error_type"] == HEARTBEAT_LOST
        job.refresh_from_db()
        assert job.status == Status.FAILED

    def test_erp_dispatch_never_goes_back_to_queue(self) -> None:
        """Não se sabe se a Superlógica recebeu: vai a ERP_FAILED, mesmo com
        tentativas sobrando, e o reenvio é o manual."""
        document = self._document(status=DocStatus.ERP_INTEGRATION_REQUESTED)
        event = ERPIntegrationRequestedEvent(
            tenant_id=self.tenant.slug,
            document_id=document.id,
            source="test",
            data={
                "connector": "superlogica",
                "payload": {},
                "idempotency_key": f"key-{uuid4()}",
            },
        ).model_dump(mode="json")
        job = self._running_job(
            document, Step.ERP_DISPATCH, payload=event, max_attempts=3
        )
        assert job.attempts < job.max_attempts

        with mock.patch("erp_export.outcome.event_bus_from_env"):
            report = self._reap()

        assert report.failed == [job.id]
        job.refresh_from_db()
        assert job.status == Status.FAILED
        assert self._reload(document).status == DocStatus.ERP_FAILED

    def test_missing_tenant_only_fails_the_job(self) -> None:
        document = self._document()
        job = self._running_job(document, attempts=5, tenant_schema="tenant_ghost")

        report = self._reap()

        assert report.failed == [job.id]
        job.refresh_from_db()
        assert job.status == Status.FAILED
        assert self._reload(document).status == DocStatus.RECEIVED

    def test_effect_error_rolls_back_only_that_job(self) -> None:
        broken_doc = self._document()
        good_doc = self._document()
        broken = self._running_job(broken_doc, attempts=5, heartbeat_age=LEASE + 600)
        good = self._running_job(good_doc, attempts=5)

        from jobqueue import effects

        real_effect = effects.apply_failure_effect

        def flaky(job, outcome):
            if job.id == broken.id:
                raise RuntimeError("efeito quebrou")
            return real_effect(job, outcome)

        with mock.patch("jobqueue.effects.apply_failure_effect", side_effect=flaky):
            report = self._reap()

        assert report.errors == [broken.id]
        assert report.failed == [good.id]
        broken.refresh_from_db()
        assert broken.status == Status.RUNNING  # tenta de novo na próxima passada
        assert self._reload(broken_doc).status == DocStatus.RECEIVED
        good.refresh_from_db()
        assert good.status == Status.FAILED
        assert self._reload(good_doc).status == DocStatus.OCR_FAILED

        # Na passada seguinte, sem o erro, o job é recuperado.
        assert self._reap().failed == [broken.id]

    # --- interação com o worker ------------------------------------------------

    def test_old_worker_loses_the_lock_and_does_not_chain(self) -> None:
        document = self._document()
        job = self._running_job(document)
        self._reap()

        # O worker "morto" acorda e tenta finalizar com sucesso.
        zombie = Worker(
            alive_file=None,
            reaper_interval=None,
            step_runner=lambda job, tenant: StepResult.success(),
        )
        stale = ProcessingJob.objects.get(id=job.id)
        zombie.run_job(
            ClaimedJob(
                id=stale.id,
                tenant_schema=stale.tenant_schema,
                document_id=stale.document_id,
                step=stale.step,
                attempts=1,
                max_attempts=stale.max_attempts,
                orchestration_run_id=job.orchestration_run_id,
                triggered_by="",
            ),
            LOCKED_BY,
        )

        job.refresh_from_db()
        assert job.status == Status.QUEUED
        assert not ProcessingJob.objects.filter(step=Step.EXTRACTION).exists()

    def test_reaper_tick_of_the_worker_runs_a_pass(self) -> None:
        job = self._running_job(self._document())

        report = self.worker.reaper_tick()

        assert report is not None and report.requeued == [job.id]

    def test_reaper_thread_starts_and_stops_with_the_worker(self) -> None:
        job = self._running_job(self._document())
        stop = threading.Event()
        worker = Worker(
            alive_file=None,
            concurrency=1,
            poll_interval=0.05,
            reaper_interval=0.05,
            shutdown_grace=1,
            steps=(Step.ERP_DISPATCH,),  # não pega o job de OCR devolvido
            stop_event=stop,
        )
        runner = threading.Thread(target=worker.run)
        runner.start()
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if ProcessingJob.objects.get(id=job.id).status == Status.QUEUED:
                    break
                time.sleep(0.05)
        finally:
            stop.set()
            runner.join(10)

        assert not runner.is_alive()
        assert ProcessingJob.objects.get(id=job.id).status == Status.QUEUED

    # --- concorrência --------------------------------------------------------

    def test_a_job_locked_by_another_reaper_is_skipped(self) -> None:
        """SKIP LOCKED: com um job travado por outra transação (outro worker no
        meio da passada), o reaper trata os outros e não espera."""
        locked = self._running_job(self._document(), heartbeat_age=LEASE + 600)
        free = self._running_job(self._document())
        holding = threading.Event()
        release = threading.Event()

        def hold_lock() -> None:
            try:
                with transaction.atomic():
                    list(ProcessingJob.objects.select_for_update().filter(id=locked.id))
                    holding.set()
                    release.wait(10)
            finally:
                connection.close()

        holder = threading.Thread(target=hold_lock)
        holder.start()
        try:
            assert holding.wait(5)
            started = time.monotonic()
            report = self._reap()
            elapsed = time.monotonic() - started
        finally:
            release.set()
            holder.join(10)

        assert report.requeued == [free.id]
        assert elapsed < 5
        locked.refresh_from_db()
        assert locked.status == Status.RUNNING
        assert self._reap().requeued == [locked.id]

    def test_two_concurrent_passes_reap_each_job_once(self) -> None:
        jobs = [self._running_job(self._document()) for _ in range(4)]
        reports: list = []

        def run() -> None:
            try:
                reports.append(self._reap())
            finally:
                connection.close()

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)

        reaped = [job_id for report in reports for job_id in report.requeued]
        assert sorted(reaped) == sorted(job.id for job in jobs)
        assert all(ProcessingJob.objects.get(id=job.id).attempts == 1 for job in jobs)
