"""Enfileira o que ficou fora da fila durável (AR-34).

Roda pelo comando `manage.py enqueue_pending_documents`, um tenant por vez, no
schema corrente. Serve para a troca do pool em memória pela fila (os documentos
que o pool deixou pela metade) e, depois, como ferramenta de recuperação.

Por tenant, nesta ordem:

1. fecha como FAILED os runs RUNNING que nenhum job ativo referencia e que
   começaram antes do corte (o corte protege o OCR manual síncrono em curso);
2. enfileira `ocr` para os documentos RECEIVED sem `raw_text_uri`;
3. enfileira `extraction` para os documentos com `metadata.extraction.state`
   "running" num status onde a extração pode rodar, e para OCR_COMPLETED sem
   extração (sem `ExtractionResult` e sem `state`). Uma extração que já falhou
   (`state` "failed") não volta sozinha: refazer a chamada paga é decisão de
   quem opera (retry de etapa).

Enfileira sem `force`: a pré-checagem do AR-33 (`jobqueue/dispatch.py:precheck`)
pula o que já está feito, então um documento com o texto no storage segue
direto para a extração. É idempotente: o `enqueue` devolve o job ativo em vez de
criar outro (índice único parcial), e rodar de novo não cria nada.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from jobqueue.models import ProcessingJob
from jobqueue.services import enqueue

logger = logging.getLogger(__name__)

TRIGGERED_BY = "backfill"
DEFAULT_RUN_OLDER_THAN = timedelta(minutes=10)


@dataclass
class BackfillResult:
    closed_run_ids: list[str] = field(default_factory=list)
    ocr_created: list[str] = field(default_factory=list)
    ocr_existing: list[str] = field(default_factory=list)
    extraction_created: list[str] = field(default_factory=list)
    extraction_existing: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.closed_run_ids or self.ocr_created or self.extraction_created)


def _active_run_ids(schema: str) -> set[str]:
    return set(
        ProcessingJob.objects.filter(
            tenant_schema=schema, status__in=ProcessingJob.ACTIVE_STATUSES
        )
        .exclude(orchestration_run_id="")
        .values_list("orchestration_run_id", flat=True)
    )


def ocr_candidates():
    from documents.models import Document

    return Document.objects.filter(status=Document.Status.RECEIVED).filter(
        Q(raw_text_uri="") | Q(raw_text_uri__isnull=True)
    )


def extraction_candidates():
    from documents.models import Document
    from documents.services.ocr_processor import EXTRACTION_JOB_EXPECTED_FROM

    stuck_running = Q(
        metadata__extraction__state="running",
        status__in=EXTRACTION_JOB_EXPECTED_FROM,
    )
    never_extracted = Q(
        status=Document.Status.OCR_COMPLETED, extraction_result__isnull=True
    ) & (
        # NOT IN com a chave ausente dá NULL no SQL: o isnull cobre o
        # documento que nunca tentou a extração.
        Q(metadata__extraction__state__isnull=True)
        | ~Q(metadata__extraction__state__in=["completed", "running", "failed"])
    )
    return Document.objects.filter(stuck_running | never_extracted)


def enqueue_pending(
    *,
    dry_run: bool = False,
    run_older_than: timedelta = DEFAULT_RUN_OLDER_THAN,
    now=None,
) -> BackfillResult:
    """Uma passada no schema corrente. Ver o docstring do módulo."""
    from orchestrator.models import OrchestrationRun

    from jobqueue.services import active_job

    schema = connection.schema_name
    now = now or timezone.now()
    result = BackfillResult()

    stale_runs = OrchestrationRun.objects.filter(
        status=OrchestrationRun.Status.RUNNING,
        started_at__lt=now - run_older_than,
    ).exclude(run_id__in=_active_run_ids(schema))
    result.closed_run_ids = list(stale_runs.values_list("run_id", flat=True))
    if result.closed_run_ids and not dry_run:
        OrchestrationRun.objects.filter(
            run_id__in=result.closed_run_ids,
            status=OrchestrationRun.Status.RUNNING,
        ).update(status=OrchestrationRun.Status.FAILED, finished_at=now)

    for step, candidates, created, existing in (
        (
            ProcessingJob.Step.OCR,
            ocr_candidates(),
            result.ocr_created,
            result.ocr_existing,
        ),
        (
            ProcessingJob.Step.EXTRACTION,
            extraction_candidates(),
            result.extraction_created,
            result.extraction_existing,
        ),
    ):
        for document_id in candidates.order_by("created_at").values_list(
            "id", flat=True
        ):
            if dry_run:
                bucket = existing if active_job(document_id, [step]) else created
                bucket.append(str(document_id))
                continue
            with transaction.atomic():
                _job, was_created = enqueue(
                    document_id, step, triggered_by=TRIGGERED_BY
                )
            (created if was_created else existing).append(str(document_id))

    return result
