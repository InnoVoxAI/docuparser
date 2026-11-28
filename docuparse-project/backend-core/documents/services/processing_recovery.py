"""Recuperação de documentos que ficaram parados no processamento em segundo plano.

O processamento roda na fila durável (`jobqueue`), e quem recupera um job com o
worker morto é o reaper (`jobqueue/reaper.py`, em até lease + 30 s). Este sweeper
é a defesa para o que ficou **fora** da fila: um documento em RECEIVED sem job
(ex.: o enqueue nunca aconteceu) ou um run do orquestrador RUNNING para sempre,
que faz o frontend consultar o status sem fim.

Documentos com job ativo (`queued`, inclusive esperando o backoff, ou `running`)
e runs referenciados por um job ativo são ignorados: são do reaper.

A extração tem o mesmo problema: ela grava `metadata.extraction.state="running"`
antes de chamar o LLM, e se a thread morre o estado fica "running" para sempre
(na automática o documento fica em OCR_COMPLETED; na manual, em qualquer status).

`sweep_stuck_processing` fecha esses runs como FAILED, tira os documentos de
RECEIVED para OCR_FAILED e marca a extração presa como `failed` (o status do
documento não muda, igual a uma falha real de extração), de onde tudo pode ser
reprocessado. Roda pelo comando `manage.py sweep_stuck_documents` (CronJob, a
cada 30 min com `--older-than-minutes 60`), um schema de tenant por vez. É idempotente: rodar de novo não altera nada.

Não mexe em ERP_INTEGRATION_REQUESTED: com `SuperlogicaMode.DISABLED` o
documento fica nesse status de propósito.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from orchestrator.models import OrchestrationRun

from documents.models import Document

logger = logging.getLogger(__name__)

STUCK_ERROR_TYPE = "StuckInQueue"


def mark_received_document_failed(document_id, *, error_type: str, error: str) -> bool:
    """Move o documento de RECEIVED para OCR_FAILED, guardando o motivo em
    `metadata.processing_error`. Não mexe em documento que já avançou.
    Devolve True se o documento foi alterado."""
    with transaction.atomic():
        document = (
            Document.objects.select_for_update()
            .filter(id=document_id, status=Document.Status.RECEIVED)
            .first()
        )
        if document is None:
            return False
        document.status = Document.Status.OCR_FAILED
        document.metadata = {
            **(document.metadata or {}),
            "processing_error": {"error_type": error_type, "error": error[:500]},
        }
        document.save(update_fields=["status", "metadata", "updated_at"])
    return True


def mark_stuck_extraction_failed(
    document_id, *, cutoff, error_type: str, error: str
) -> bool:
    """Troca `metadata.extraction.state` de "running" para "failed", se o
    documento continua sem alteração desde o corte (conferido sob lock, para
    não atropelar uma extração que terminou entre a busca e aqui). O status
    do documento não muda. Devolve True se o documento foi alterado."""
    with transaction.atomic():
        document = (
            Document.objects.select_for_update()
            .filter(
                id=document_id,
                metadata__extraction__state="running",
                updated_at__lt=cutoff,
            )
            .first()
        )
        if document is None:
            return False
        metadata = dict(document.metadata or {})
        metadata["extraction"] = {
            **(metadata.get("extraction") or {}),
            "state": "failed",
            "error_type": error_type,
            "error": error[:500],
            "updated_at": timezone.now().isoformat(),
        }
        document.metadata = metadata
        document.save(update_fields=["metadata", "updated_at"])
    return True


# Status de onde a falha definitiva do OCR na fila (AR-33) leva a OCR_FAILED.
# Um documento que já tinha avançado (ex.: `retry_ocr` sobre VALIDATION_PENDING)
# mantém o status e só ganha o motivo no metadata.
OCR_FAILURE_FROM = (Document.Status.RECEIVED, Document.Status.OCR_FAILED)


def record_ocr_failure(document_id, *, error_type: str, error: str, **details) -> bool:
    """Falha definitiva do job `ocr` (AR-33): grava `metadata.processing_error`,
    no mesmo formato do sweeper, e leva o documento a OCR_FAILED se ele estava em
    RECEIVED ou OCR_FAILED. Roda sob trava, dentro da transação do chamador.
    Devolve True se o status mudou."""
    with transaction.atomic():
        document = Document.objects.select_for_update().filter(id=document_id).first()
        if document is None:
            return False
        document.metadata = {
            **(document.metadata or {}),
            "processing_error": {
                "error_type": error_type,
                "error": error[:500],
                **details,
            },
        }
        changed = document.status in OCR_FAILURE_FROM
        if changed:
            document.status = Document.Status.OCR_FAILED
        document.save(update_fields=["status", "metadata", "updated_at"])
    return changed


def record_extraction_failure(
    document_id, *, error_type: str, error: str, **details
) -> bool:
    """Falha definitiva do job `extraction` (AR-33): `metadata.extraction.state`
    vira "failed" (como no sweeper), a não ser que já esteja "completed". O status
    do documento não muda. Devolve True se o documento foi alterado."""
    with transaction.atomic():
        document = Document.objects.select_for_update().filter(id=document_id).first()
        if document is None:
            return False
        metadata = dict(document.metadata or {})
        extraction = metadata.get("extraction") or {}
        if extraction.get("state") == "completed":
            return False
        metadata["extraction"] = {
            **extraction,
            "state": "failed",
            "error_type": error_type,
            "error": error[:500],
            "updated_at": timezone.now().isoformat(),
            **details,
        }
        document.metadata = metadata
        document.save(update_fields=["metadata", "updated_at"])
    return True


@dataclass
class SweepResult:
    stale_run_ids: list[str] = field(default_factory=list)
    stuck_document_ids: list[str] = field(default_factory=list)
    stuck_extraction_ids: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(
            self.stale_run_ids or self.stuck_document_ids or self.stuck_extraction_ids
        )


def _active_jobs(schema: str):
    from jobqueue.models import ProcessingJob

    return ProcessingJob.objects.filter(
        tenant_schema=schema, status__in=ProcessingJob.ACTIVE_STATUSES
    )


def oldest_queued_job_age(now=None) -> tuple[float | None, int]:
    """Idade, em minutos, do job `queued` mais antigo já liberado para rodar
    (`run_after` vencido), de todos os tenants, e quantos estão nessa situação.
    `(None, 0)` com a fila em dia."""
    from django.db.models import Min
    from jobqueue.models import ProcessingJob

    now = now or timezone.now()
    ready = ProcessingJob.objects.filter(
        status=ProcessingJob.Status.QUEUED, run_after__lte=now
    )
    agg = ready.aggregate(oldest=Min("run_after"))
    if agg["oldest"] is None:
        return None, 0
    return (now - agg["oldest"]).total_seconds() / 60, ready.count()


def sweep_stuck_processing(
    *, older_than: timedelta, dry_run: bool = False, now=None
) -> SweepResult:
    """Varre o schema atual. Considera parado:

    - run RUNNING iniciado antes do corte e sem job ativo que o referencie;
    - documento em RECEIVED sem alteração desde o corte, sem job ativo e sem
      run RUNNING recente (um run recente é processamento em andamento);
    - documento, em qualquer status, com `metadata.extraction.state="running"`
      sem alteração desde o corte e sem run RUNNING recente. Toda gravação do
      estado da extração também atualiza `Document.updated_at`, então o corte
      por `updated_at` já cobre `metadata.extraction.updated_at`. Também sem
      job ativo.
    """
    from django.db import connection

    now = now or timezone.now()
    cutoff = now - older_than
    result = SweepResult()
    active_jobs = _active_jobs(connection.schema_name)
    queued_document_ids = list(active_jobs.values_list("document_id", flat=True))
    job_run_ids = list(
        active_jobs.exclude(orchestration_run_id="").values_list(
            "orchestration_run_id", flat=True
        )
    )

    stale_runs = OrchestrationRun.objects.filter(
        status=OrchestrationRun.Status.RUNNING, started_at__lt=cutoff
    ).exclude(run_id__in=job_run_ids)
    result.stale_run_ids = list(stale_runs.values_list("run_id", flat=True))
    if result.stale_run_ids and not dry_run:
        OrchestrationRun.objects.filter(run_id__in=result.stale_run_ids).update(
            status=OrchestrationRun.Status.FAILED, finished_at=now
        )

    active_document_ids = OrchestrationRun.objects.filter(
        status=OrchestrationRun.Status.RUNNING,
        started_at__gte=cutoff,
        document_id__isnull=False,
    ).values_list("document_id", flat=True)
    candidates = (
        Document.objects.filter(status=Document.Status.RECEIVED, updated_at__lt=cutoff)
        .exclude(id__in=active_document_ids)
        .exclude(id__in=queued_document_ids)
        .values_list("id", flat=True)
    )

    minutes = int(older_than.total_seconds() // 60)
    message = (
        f"Sem progresso no processamento há mais de {minutes} min; "
        "marcado como falho pela varredura. Reprocesse o documento."
    )
    for document_id in candidates:
        if dry_run or mark_received_document_failed(
            document_id, error_type=STUCK_ERROR_TYPE, error=message
        ):
            result.stuck_document_ids.append(str(document_id))

    extraction_candidates = (
        Document.objects.filter(
            metadata__extraction__state="running", updated_at__lt=cutoff
        )
        .exclude(id__in=active_document_ids)
        .exclude(id__in=queued_document_ids)
        .values_list("id", flat=True)
    )
    extraction_message = (
        f"Extração sem progresso há mais de {minutes} min; marcada como falha "
        "pela varredura. Rode a extração de novo."
    )
    for document_id in extraction_candidates:
        if dry_run or mark_stuck_extraction_failed(
            document_id,
            cutoff=cutoff,
            error_type=STUCK_ERROR_TYPE,
            error=extraction_message,
        ):
            result.stuck_extraction_ids.append(str(document_id))

    return result
