"""Importa os uploads cujo aviso do backend-com ao core falhou (AR-60/61).

O com grava `documents/{slug}/{id}/pending-core-sync.json` quando o aviso termina
em `timeout` ou `failed`. Este comando, para cada tenant ativo, pega os marcadores
mais velhos que `--older-than-minutes` e cria o documento pelo mesmo caminho do
handler HTTP (ver `documents/services/document_received.py`).

Feito para rodar periodicamente (CronJob `docuparser-core-replay-pending` no k3s,
a cada 10 min). Idempotente: sem marcadores novos, não altera nada. Sai com
código 1 se algum tenant ou marcador falhar, para o CronJob registrar o erro.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django_tenants.utils import get_public_schema_name, tenant_context
from docuparse_storage import get_storage

from documents.services.document_received import replay_pending_ingest

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Cria os documentos dos uploads cujo aviso do backend-com ao core falhou "
        "(marcador pending-core-sync.json no storage) e apaga os marcadores."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--older-than-minutes",
            type=int,
            default=5,
            help="Idade mínima do marcador (default: 5). Evita disputar com um "
            "aviso que ainda está em andamento.",
        )
        parser.add_argument(
            "--tenant", help="Slug de um tenant. Sem isto, varre todos os ativos."
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Só lista o que seria feito.",
        )

    def handle(self, *args, **options) -> None:
        from tenants.models import Tenant

        if options["older_than_minutes"] < 0:
            raise CommandError("--older-than-minutes precisa ser >= 0.")
        older_than = timedelta(minutes=options["older_than_minutes"])
        dry_run = options["dry_run"]

        tenants = Tenant.objects.exclude(schema_name=get_public_schema_name())
        if options["tenant"]:
            tenants = tenants.filter(slug=options["tenant"])
            if not tenants.exists():
                raise CommandError(f"Tenant '{options['tenant']}' não existe.")
        else:
            tenants = tenants.filter(is_active=True)

        storage = get_storage()
        failed: list[str] = []
        prefix = "[dry-run] " if dry_run else ""
        totals = {"imported": 0, "already_present": 0, "duplicates": 0, "errors": 0}
        for tenant in tenants:
            try:
                with tenant_context(tenant):
                    result = replay_pending_ingest(
                        storage, tenant.slug, older_than=older_than, dry_run=dry_run
                    )
            except Exception:
                logger.exception(
                    "replay_pending_ingest_failed | tenant=%s", tenant.slug
                )
                failed.append(tenant.slug)
                continue

            totals["imported"] += len(result.imported)
            totals["already_present"] += len(result.already_present)
            totals["duplicates"] += len(result.duplicates)
            totals["errors"] += len(result.errors)
            if result.errors:
                failed.append(tenant.slug)
            if result.changed or result.errors:
                logger.warning(
                    "replay_pending_ingest | tenant=%s | dry_run=%s | imported=%s | "
                    "already_present=%s | duplicates=%s | too_recent=%s | errors=%s",
                    tenant.slug,
                    dry_run,
                    result.imported,
                    result.already_present,
                    result.duplicates,
                    len(result.too_recent),
                    len(result.errors),
                )
            self.stdout.write(
                f"{prefix}{tenant.slug}: {len(result.imported)} importado(s), "
                f"{len(result.already_present)} já no banco, "
                f"{len(result.duplicates)} duplicado(s), "
                f"{len(result.too_recent)} recente(s) demais, "
                f"{len(result.errors)} erro(s)"
            )

        logger.info(
            "replay_pending_ingest_summary | dry_run=%s | imported=%s | "
            "already_present=%s | duplicates=%s | errors=%s | failed_tenants=%s",
            dry_run,
            totals["imported"],
            totals["already_present"],
            totals["duplicates"],
            totals["errors"],
            len(failed),
        )
        if failed:
            raise CommandError(
                f"Replay de pendências falhou nos tenants: {', '.join(failed)}"
            )
