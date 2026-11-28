"""Recuperação de jobs com heartbeat perdido (AR-34).

Um worker morto (`kill -9`, OOM, pod removido sem o prazo de parada) deixa os
seus jobs `running` sem ninguém para terminá-los, e o índice único parcial
impede enfileirar a mesma etapa de novo. O reaper roda numa thread do próprio
worker (`Worker._reaper_loop`, a cada `DOCUPARSE_JOB_REAPER_INTERVAL` s) e trata
cada job `running` cujo heartbeat é mais velho que o lease
(`DOCUPARSE_JOB_LEASE_SECONDS`):

- com tentativas sobrando, volta a `queued` com o backoff da fila, e o heartbeat
  perdido conta como tentativa;
- esgotado, vai a `failed` (`HeartbeatLost`) com o efeito do AR-33
  (`jobqueue/effects.py:apply_failure_effect`) na mesma transação;
- o `erp_dispatch` **nunca** volta à fila: não se sabe se a Superlógica recebeu,
  então vai a `failed`, que vira ERP_FAILED, e o reenvio é o manual.

Nos dois casos, o run do orquestrador que ficou RUNNING é fechado como FAILED,
como o worker faria numa falha; o próximo job o reabre (`resume`).

Um job por transação, com `FOR UPDATE SKIP LOCKED`: vários workers rodam o
reaper sem brigar, e um erro num tenant não segura os outros jobs. O heartbeat
roda numa thread separada da que executa o job, então um OCR de 300 s continua
batendo a cada 15 s e o lease vale para todas as etapas.

O worker antigo, se ainda estiver vivo (banco fora por mais que o lease),
perde a guarda `locked_by` no `_finalize` e só registra `jobqueue_job_lock_lost`.
"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass, field
from datetime import timedelta

from django.db import connection, transaction
from django.utils import timezone

from jobqueue.backoff import backoff_seconds
from jobqueue.models import ProcessingJob

logger = logging.getLogger(__name__)

HEARTBEAT_LOST = "HeartbeatLost"
DEFAULT_LEASE_SECONDS = 120
DEFAULT_REAPER_INTERVAL = 30.0
DEFAULT_BATCH_LIMIT = 50


@dataclass
class ReapReport:
    requeued: list[int] = field(default_factory=list)
    failed: list[int] = field(default_factory=list)
    errors: list[int] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.requeued) + len(self.failed)


def _table() -> str:
    from jobqueue.worker import _table as worker_table

    return worker_table()


def reap_expired(
    *,
    lease_seconds: float = DEFAULT_LEASE_SECONDS,
    limit: int = DEFAULT_BATCH_LIMIT,
    rng: random.Random | None = None,
) -> ReapReport:
    """Uma passada: trata até `limit` jobs vencidos, um por transação."""
    report = ReapReport()
    skip: list[int] = []
    for _ in range(limit):
        try:
            job_id = _reap_one(
                lease_seconds=lease_seconds, skip=skip, rng=rng, report=report
            )
        except _ReapFailed as exc:
            report.errors.append(exc.job_id)
            skip.append(exc.job_id)
            continue
        finally:
            connection.set_schema_to_public()
        if job_id is None:
            break
    return report


class _ReapFailed(Exception):
    def __init__(self, job_id: int) -> None:
        super().__init__(job_id)
        self.job_id = job_id


def _reap_one(
    *,
    lease_seconds: float,
    skip: list[int],
    rng: random.Random | None,
    report: ReapReport,
) -> int | None:
    from jobqueue.worker import Outcome, job_from_row

    connection.set_schema_to_public()
    claimed = None
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                # clock_timestamp(), e não now(): numa transação, now() é o
                # horário do BEGIN.
                cursor.execute(
                    f"""
                    SELECT id, tenant_schema, document_id, step, attempts,
                           max_attempts, orchestration_run_id, triggered_by,
                           payload, locked_by
                      FROM {_table()}
                     WHERE status = 'running'
                       AND COALESCE(heartbeat_at, locked_at, updated_at)
                           < clock_timestamp() - make_interval(secs => %s)
                       AND NOT (id = ANY(%s))
                     ORDER BY heartbeat_at NULLS FIRST, id
                     FOR UPDATE SKIP LOCKED
                     LIMIT 1
                    """,
                    [float(lease_seconds), skip],
                )
                row = cursor.fetchone()
            if row is None:
                return None
            claimed = job_from_row(row)
            previous_owner = row[9]
            message = (
                f"Sem heartbeat há mais de {int(lease_seconds)} s "
                f"(worker {previous_owner or '?'}); "
            )
            requeue = (
                claimed.step != ProcessingJob.Step.ERP_DISPATCH
                and claimed.attempts < claimed.max_attempts
            )
            if requeue:
                delay = backoff_seconds(max(claimed.attempts, 1), rng=rng)
                _requeue(claimed, message + "devolvido à fila.", delay)
                _close_run(claimed)
                outcome_label = "queued"
            else:
                outcome = Outcome(
                    status=ProcessingJob.Status.FAILED,
                    error_type=HEARTBEAT_LOST,
                    error_message=message + "tentativas esgotadas.",
                )
                _fail(claimed, outcome)
                _close_run(claimed)
                outcome_label = "failed"
    except Exception as exc:
        if claimed is None:
            raise
        logger.exception(
            "jobqueue_reaper_job_error | job_id=%s | step=%s | tenant=%s",
            claimed.id,
            claimed.step,
            claimed.tenant_schema,
        )
        raise _ReapFailed(claimed.id) from exc

    (report.requeued if outcome_label == "queued" else report.failed).append(claimed.id)
    logger.warning(
        "jobqueue_job_reaped | job_id=%s | step=%s | document_id=%s | tenant=%s | "
        "attempt=%s/%s | previous_owner=%s | status=%s",
        claimed.id,
        claimed.step,
        claimed.document_id,
        claimed.tenant_schema,
        claimed.attempts,
        claimed.max_attempts,
        previous_owner,
        outcome_label,
    )
    return claimed.id


def _requeue(job, message: str, delay: float) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            UPDATE {_table()}
               SET status = 'queued',
                   run_after = %s,
                   locked_by = '', locked_at = NULL, heartbeat_at = NULL,
                   last_error_type = %s, last_error_message = %s,
                   updated_at = now()
             WHERE id = %s AND status = 'running'
            """,
            [
                timezone.now() + timedelta(seconds=delay),
                HEARTBEAT_LOST,
                message,
                job.id,
            ],
        )


def _fail(job, outcome) -> None:
    from jobqueue.effects import apply_failure_effect

    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            UPDATE {_table()}
               SET status = 'failed', finished_at = now(),
                   locked_by = '', heartbeat_at = NULL,
                   last_error_type = %s, last_error_message = %s,
                   updated_at = now()
             WHERE id = %s AND status = 'running'
            """,
            [outcome.error_type, outcome.error_message, job.id],
        )
    tenant = _load_tenant(job.tenant_schema)
    if tenant is None:
        logger.warning(
            "jobqueue_reaper_tenant_missing | job_id=%s | tenant=%s",
            job.id,
            job.tenant_schema,
        )
        return
    connection.set_tenant(tenant)
    apply_failure_effect(job, outcome)


def _close_run(job) -> None:
    """Fecha como FAILED o run que o worker morto deixou RUNNING."""
    if not job.orchestration_run_id:
        return
    tenant = _load_tenant(job.tenant_schema)
    if tenant is None:
        return
    from orchestrator.models import OrchestrationRun

    connection.set_tenant(tenant)
    OrchestrationRun.objects.filter(
        run_id=job.orchestration_run_id, status=OrchestrationRun.Status.RUNNING
    ).update(status=OrchestrationRun.Status.FAILED, finished_at=timezone.now())


def _load_tenant(schema_name: str):
    from tenants.models import Tenant

    connection.set_schema_to_public()
    return Tenant.objects.filter(schema_name=schema_name).first()
