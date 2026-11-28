"""Enfileira na fila durável os documentos que ficaram fora dela (AR-34).

    python manage.py enqueue_pending_documents [--tenant SLUG] [--dry-run]
                                              [--run-older-than-minutes 10]

Roda à mão (ou num Job do k8s) **depois** do rollout da fase 2, quando os pods
antigos, com o pool em memória, já saíram. Idempotente: rodar de novo não
enfileira nada que já esteja na fila. Sai com código 1 se algum tenant falhar.
Critérios em `jobqueue/backfill.py`.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django_tenants.utils import get_public_schema_name, schema_context

from jobqueue.backfill import DEFAULT_RUN_OLDER_THAN, enqueue_pending

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Fecha runs RUNNING sem job ativo e enfileira ocr/extraction para os "
        "documentos parados fora da fila."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--tenant", help="Slug de um tenant. Sem isto, passa por todos os ativos."
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Só lista o que seria feito."
        )
        parser.add_argument(
            "--run-older-than-minutes",
            type=int,
            default=int(DEFAULT_RUN_OLDER_THAN.total_seconds() // 60),
            help="Idade mínima de um run RUNNING sem job para ser fechado (default: 10).",
        )

    def handle(self, *args, **options) -> None:
        from tenants.models import Tenant

        if options["run_older_than_minutes"] < 0:
            raise CommandError("--run-older-than-minutes precisa ser >= 0.")
        run_older_than = timedelta(minutes=options["run_older_than_minutes"])
        dry_run = options["dry_run"]

        tenants = Tenant.objects.exclude(schema_name=get_public_schema_name())
        if options["tenant"]:
            tenants = tenants.filter(slug=options["tenant"])
            if not tenants.exists():
                raise CommandError(f"Tenant '{options['tenant']}' não existe.")
        else:
            tenants = tenants.filter(is_active=True)

        failed_tenants: list[str] = []
        prefix = "[dry-run] " if dry_run else ""
        for tenant in tenants:
            try:
                with schema_context(tenant.schema_name):
                    result = enqueue_pending(
                        dry_run=dry_run, run_older_than=run_older_than
                    )
            except Exception:
                logger.exception(
                    "enqueue_pending_documents_failed | tenant=%s", tenant.slug
                )
                failed_tenants.append(tenant.slug)
                continue

            logger.info(
                "enqueue_pending_documents | tenant=%s | dry_run=%s | closed_runs=%s | "
                "ocr_created=%s | ocr_existing=%s | extraction_created=%s | "
                "extraction_existing=%s",
                tenant.slug,
                dry_run,
                len(result.closed_run_ids),
                len(result.ocr_created),
                len(result.ocr_existing),
                len(result.extraction_created),
                len(result.extraction_existing),
            )
            self.stdout.write(
                f"{prefix}{tenant.slug}: {len(result.closed_run_ids)} run(s) fechados, "
                f"ocr {len(result.ocr_created)} novo(s) / {len(result.ocr_existing)} já na fila, "
                f"extraction {len(result.extraction_created)} novo(s) / "
                f"{len(result.extraction_existing)} já na fila"
            )
            for document_id in result.ocr_created:
                self.stdout.write(f"  ocr {document_id}")
            for document_id in result.extraction_created:
                self.stdout.write(f"  extraction {document_id}")

        if failed_tenants:
            raise CommandError(
                f"Backfill falhou nos tenants: {', '.join(failed_tenants)}"
            )
