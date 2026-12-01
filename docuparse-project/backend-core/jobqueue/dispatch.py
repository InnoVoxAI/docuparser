"""O que cada etapa da fila executa (AR-32).

O worker já trocou para o tenant do job antes de chamar `run_step`. As etapas
`ocr` e `extraction` chamam as funções de hoje pelas variantes `*_job_task`
(`max_attempts=1`), dentro do run de orquestração do documento, retomado pelo
`orchestration_run_id` do job. O `@task` nunca levanta: a classe do erro chega
em `TaskResult.error.retryable`.

O `erp_dispatch` chama `consume_erp_integration_requested` como o pool faz
hoje, sem run nem `@task`: o conector já publica `erp.sent`/`erp.failed`, e a
política da etapa é uma tentativa só. Uma exceção ali sobe para o worker.

Idempotência (AR-33), checada antes do `@task` e fora do run (um job pulado não
grava `TaskExecution`):

- `ocr`: com `raw_text_uri` preenchido e o objeto no storage, não chama o
  backend-ocr. Só garante OCR_COMPLETED, e o worker encadeia a extração.
- `extraction`: com `metadata.extraction.state == "completed"`, termina sem
  chamar o LLM.
- `payload["force"]` desliga as duas checagens.
- Documento num status em que a etapa não pode gravar (aprovado, rejeitado,
  ERP_*): o job termina `cancelled`. O mesmo vale se o status mudar durante a
  chamada paga (`DocumentStatusChanged`, levantada pela gravação travada).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from docuparse_orchestrator._run_context import current_attempt_override
from docuparse_orchestrator.context import orchestration_run
from docuparse_orchestrator.persistence import default_django_run_writer

from jobqueue.models import ProcessingJob
from jobqueue.services import FORCE_KEY, RUN_NAME_KEY

if TYPE_CHECKING:
    from jobqueue.worker import ClaimedJob

# Nome do run que o dashboard de processos lê (o mesmo do antigo pool em
# memória). O job pode trocá-lo por `payload["run_name"]` (o retry de etapa usa
# `retry_<step>`, AR-31).
DOCUMENT_RUN_NAME = "document_processing"

STATUS_CHANGED_ERROR = "DocumentStatusChanged"

logger = logging.getLogger(__name__)


def run_name_for(job: ClaimedJob) -> str:
    payload = job.payload if isinstance(job.payload, dict) else {}
    return payload.get(RUN_NAME_KEY) or DOCUMENT_RUN_NAME


def is_forced(job: ClaimedJob) -> bool:
    payload = job.payload if isinstance(job.payload, dict) else {}
    return bool(payload.get(FORCE_KEY))


@dataclass(frozen=True)
class StepResult:
    ok: bool
    retryable: bool = False
    error_type: str = ""
    error_message: str = ""
    # O documento mudou de status e a etapa não pode gravar: job `cancelled`.
    cancelled: bool = False
    # Sucesso sem efeito, por exemplo `skipped_no_schema` na extração (AR-90).
    # O worker grava em `ProcessingJob.payload["outcome"]`.
    outcome: str = ""

    @classmethod
    def success(cls, outcome: str = "") -> StepResult:
        return cls(ok=True, outcome=outcome)

    @classmethod
    def status_changed(cls, message: str) -> StepResult:
        return cls(
            ok=False,
            cancelled=True,
            error_type=STATUS_CHANGED_ERROR,
            error_message=message,
        )


def run_step(job: ClaimedJob, tenant: Any) -> StepResult:
    from documents.services import ocr_processor

    if job.step in (ProcessingJob.Step.OCR, ProcessingJob.Step.EXTRACTION):
        short_circuit = precheck(job)
        if short_circuit is not None:
            return short_circuit

    if job.step == ProcessingJob.Step.OCR:
        return _run_task(
            job, ocr_processor.ocr_job_task, job.document_id, tenant_slug=tenant.slug
        )
    if job.step == ProcessingJob.Step.EXTRACTION:
        return _run_task(job, ocr_processor.extraction_job_task, job.document_id)
    if job.step == ProcessingJob.Step.ERP_DISPATCH:
        from documents.services.event_consumers import (
            consume_erp_integration_requested,
        )

        consume_erp_integration_requested(job.payload)
        return StepResult.success()
    raise ValueError(f"Etapa desconhecida: {job.step!r}")


class _OwnedRunWriter:
    """Fecha o run só se o job ainda for deste worker (AR-36).

    Um worker que perdeu o lease (o reaper devolveu o job e outro worker o
    concluiu) ainda termina o `@task` e fecharia o run, regravando um
    COMPLETED como FAILED. A guarda `locked_by` do `_finalize` protege o job e
    o documento, mas não o run. Aqui a checagem e o update ficam na mesma
    transação, com `FOR SHARE` na linha do job: o reaper (`SKIP LOCKED`) e o
    claim esperam ou pulam até o commit.
    """

    def __init__(self, job: ClaimedJob) -> None:
        self._job = job

    def resume(self, run_id: str, name: str, **kwargs: Any) -> None:
        default_django_run_writer.resume(run_id, name, **kwargs)

    def start(self, run_id: str, name: str, **kwargs: Any) -> None:
        default_django_run_writer.start(run_id, name, **kwargs)

    def finish(self, run_id: str, *, status: str) -> None:
        from django.db import connection, transaction
        from django_tenants.utils import get_public_schema_name

        table = f'"{get_public_schema_name()}"."{ProcessingJob._meta.db_table}"'
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""
                    SELECT 1 FROM {table}
                     WHERE id = %s AND status = 'running' AND locked_by = %s
                     FOR SHARE
                    """,
                    [self._job.id, self._job.locked_by],
                )
                owned = cursor.fetchone() is not None
            if not owned:
                logger.warning(
                    "jobqueue_run_close_skipped_lock_lost | job_id=%s | run_id=%s "
                    "| locked_by=%s | status=%s",
                    self._job.id,
                    run_id,
                    self._job.locked_by,
                    status,
                )
                return
            default_django_run_writer.finish(run_id, status=status)


def _run_task(job: ClaimedJob, task_fn: Any, *args: Any, **kwargs: Any) -> StepResult:
    attempt_token = current_attempt_override.set(job.attempts)
    # Sem `locked_by` (chamada fora do claim do worker), fecha como antes.
    writer = _OwnedRunWriter(job) if job.locked_by else default_django_run_writer
    try:
        with orchestration_run(
            run_name_for(job),
            run_id=job.orchestration_run_id,
            resume=True,
            document_id=str(job.document_id),
            triggered_by=job.triggered_by or None,
            writer=writer,
        ):
            result = task_fn(*args, **kwargs)
    finally:
        current_attempt_override.reset(attempt_token)

    if result.status == "ok":
        return StepResult.success(str((result.payload or {}).get("outcome") or ""))
    if result.error.type == STATUS_CHANGED_ERROR:
        return StepResult.status_changed(result.error.message)
    return StepResult(
        ok=False,
        retryable=result.error.retryable,
        error_type=result.error.type,
        error_message=result.error.message,
    )


def precheck(job: ClaimedJob) -> StepResult | None:
    """Resultado do job sem chamar o serviço pago, ou None para rodar a etapa.

    Documento inexistente devolve None: o `@task` falha com `DoesNotExist`,
    como antes.
    """
    from django.db import transaction
    from documents.models import Document, DocumentStatusChanged
    from documents.services.ocr_processor import (
        EXTRACTION_JOB_EXPECTED_FROM,
        OCR_JOB_EXPECTED_FROM,
    )

    document = Document.objects.filter(id=job.document_id).first()
    if document is None:
        return None

    is_ocr = job.step == ProcessingJob.Step.OCR
    expected = OCR_JOB_EXPECTED_FROM if is_ocr else EXTRACTION_JOB_EXPECTED_FROM
    if document.status not in expected:
        return StepResult.status_changed(
            str(DocumentStatusChanged(document.id, document.status, expected))
        )
    if is_forced(job):
        return None

    if is_ocr:
        if not document.raw_text_uri or not _raw_text_stored(document.raw_text_uri):
            return None
        try:
            with transaction.atomic():
                current = document.lock_expecting(expected)
                if current in (Document.Status.RECEIVED, Document.Status.OCR_FAILED):
                    document.transition_to(Document.Status.OCR_COMPLETED)
        except DocumentStatusChanged as exc:
            return StepResult.status_changed(str(exc))
        _log_skip(job, "raw_text_already_stored")
        return StepResult.success()

    extraction = (document.metadata or {}).get("extraction") or {}
    if extraction.get("state") == "completed":
        _log_skip(job, "extraction_already_completed")
        return StepResult.success()
    return None


def _raw_text_stored(uri: str) -> bool:
    """Um HEAD no S3 (ou `is_file` no local). Erro conta como ausente: roda o OCR."""
    from docuparse_storage import get_storage

    try:
        return bool(get_storage().exists(uri))
    except Exception:
        logger.warning("jobqueue_raw_text_exists_check_failed | uri=%s", uri)
        return False


def _log_skip(job: ClaimedJob, reason: str) -> None:
    logger.info(
        "jobqueue_step_skipped | job_id=%s | step=%s | document_id=%s | reason=%s",
        job.id,
        job.step,
        job.document_id,
        reason,
    )
