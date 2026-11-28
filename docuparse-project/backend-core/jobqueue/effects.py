"""Efeito da falha definitiva de um job no documento (AR-33).

Chamado por `Worker._finalize` na mesma transação que grava o job como
`failed`, e só quando a guarda `locked_by` pegou. Assim, o job está `failed`
se, e só se, o efeito foi gravado. Um erro aqui desfaz o `failed`, e o job fica
`running` até a recuperação do AR-34.

- `ocr` → documento em OCR_FAILED (se estava em RECEIVED ou OCR_FAILED), com o
  motivo em `metadata.processing_error`. Fecha o bug do documento parado em
  RECEIVED com o run FAILED.
- `extraction` → `metadata.extraction.state="failed"`, status inalterado (como
  o sweeper).
- `erp_dispatch` → o caminho de `erp.failed` que já existe (ERP_FAILED e a
  tentativa FAILED), retentável e com resultado incerto, para a próxima
  tentativa conciliar em vez de reenviar. Só se o documento ainda estiver em
  ERP_INTEGRATION_REQUESTED.

Sem tenant (o job de `TenantNotFound`), não há documento a marcar.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from django.db import connection
from django_tenants.utils import get_public_schema_name

from jobqueue.models import ProcessingJob

if TYPE_CHECKING:
    from jobqueue.worker import ClaimedJob, Outcome

logger = logging.getLogger(__name__)


def apply_failure_effect(job: ClaimedJob, outcome: Outcome) -> None:
    if getattr(connection, "schema_name", None) in (None, get_public_schema_name()):
        return
    handler = {
        ProcessingJob.Step.OCR: _ocr_failed,
        ProcessingJob.Step.EXTRACTION: _extraction_failed,
        ProcessingJob.Step.ERP_DISPATCH: _erp_failed,
    }.get(job.step)
    if handler is not None:
        handler(job, outcome)


def _details(job: ClaimedJob) -> dict:
    return {"job_id": job.id, "attempts": job.attempts}


def _ocr_failed(job: ClaimedJob, outcome: Outcome) -> None:
    from documents.services.processing_recovery import record_ocr_failure

    changed = record_ocr_failure(
        job.document_id,
        error_type=outcome.error_type,
        error=outcome.error_message,
        **_details(job),
    )
    logger.warning(
        "jobqueue_ocr_failed_effect | job_id=%s | document_id=%s | status_changed=%s",
        job.id,
        job.document_id,
        changed,
    )


def _extraction_failed(job: ClaimedJob, outcome: Outcome) -> None:
    from documents.services.processing_recovery import record_extraction_failure

    record_extraction_failure(
        job.document_id,
        error_type=outcome.error_type,
        error=outcome.error_message,
        **_details(job),
    )


def _erp_failed(job: ClaimedJob, outcome: Outcome) -> None:
    from documents.models import Document
    from erp_export.connector import ConnectorResult
    from erp_export.errors import ExportError
    from erp_export.outcome import apply_outcome, build_outcome_event
    from events import ERPIntegrationRequestedEvent
    from pydantic import ValidationError

    try:
        request = ERPIntegrationRequestedEvent.model_validate(job.payload)
    except ValidationError:
        # Sem evento válido não há tentativa nem idempotency_key para registrar.
        logger.warning(
            "jobqueue_erp_failed_effect_skipped | job_id=%s | reason=invalid_payload",
            job.id,
        )
        return

    status = (
        Document.objects.select_for_update()
        .filter(id=request.document_id)
        .values_list("status", flat=True)
        .first()
    )
    if status != Document.Status.ERP_INTEGRATION_REQUESTED:
        # Já saiu do "ERP solicitado" (ex.: o conector gravou ERP_SENT antes do
        # erro): não sobrescrever.
        return

    built = build_outcome_event(
        request,
        ConnectorResult(
            "failed",
            error=ExportError(
                "internal_error",
                "Erro interno ao enviar ao ERP. Tente de novo.",
                retryable=True,
                outcome_unknown=True,
            ),
        ),
    )
    if built is not None:
        apply_outcome(*built)
