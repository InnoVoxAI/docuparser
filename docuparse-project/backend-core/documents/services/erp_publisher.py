from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import uuid4

from django.conf import settings
from django.db import connection, transaction
from docuparse_events import event_bus_from_env
from docuparse_observability import log_event
from events import ERPIntegrationRequestedEvent
from jobqueue.models import ProcessingJob
from jobqueue.services import enqueue

from documents.models import Document, ERPIntegrationAttempt, IntegrationSettings
from documents.services.approved_exporter import export_approved_document_json

logger = logging.getLogger(__name__)


def _current_tenant_slug() -> str:
    """Document has no tenant FK (multi-tenancy is schema-based, see the
    010-multi-tenancy-schemas migration) — derive the slug from the active
    connection schema the same way documents/services/ocr_processor.py does."""
    schema_name = connection.schema_name or "public"
    return schema_name.removeprefix("tenant_") if schema_name != "public" else "public"


def publish_erp_integration_requested(
    document: Document, connector: str = "mock"
) -> dict:
    tenant_slug = _current_tenant_slug()
    integration_settings = _integration_settings(document)
    mode = integration_settings.superlogica_mode
    if mode in (
        IntegrationSettings.SuperlogicaMode.SANDBOX,
        IntegrationSettings.SuperlogicaMode.LIVE,
    ):
        connector = "superlogica"
    idempotency_key = f"{tenant_slug}:{document.id}:erp:v1"
    attempt, _ = ERPIntegrationAttempt.objects.get_or_create(
        idempotency_key=idempotency_key,
        defaults={
            "document": document,
            "connector": connector,
            "status": ERPIntegrationAttempt.Status.REQUESTED,
            "request_payload": _canonical_payload(document, tenant_slug),
        },
    )
    if (
        attempt.status != ERPIntegrationAttempt.Status.REQUESTED
        or attempt.connector != connector
    ):
        attempt.status = ERPIntegrationAttempt.Status.REQUESTED
        attempt.connector = connector
        attempt.save(update_fields=["status", "connector", "updated_at"])

    event = ERPIntegrationRequestedEvent(
        event_id=uuid4(),
        occurred_at=datetime.now(timezone.utc),
        tenant_id=tenant_slug,
        document_id=document.id,
        correlation_id=document.correlation_id,
        source="backend-core",
        data={
            "connector": connector,
            "payload": attempt.request_payload,
            "idempotency_key": idempotency_key,
            "metadata": {
                "attempt_id": str(attempt.id),
            },
        },
    ).model_dump(mode="json")

    event_bus_from_env(settings.DOCUPARSE_LOCAL_EVENT_DIR).publish(
        "erp.integration.requested", event
    )
    # AR-31: o job existe se, e só se, a transição foi gravada. Com DISABLED
    # não enfileira (de propósito: nada pode ir ao ERP por engano).
    with transaction.atomic():
        document.transition_to(Document.Status.ERP_INTEGRATION_REQUESTED)
        if mode != IntegrationSettings.SuperlogicaMode.DISABLED:
            _enqueue_erp_dispatch(document, event)
    log_event(
        logger,
        "erp.integration.requested published",
        tenant_id=tenant_slug,
        document_id=str(document.id),
        correlation_id=str(document.correlation_id),
        event_type="erp.integration.requested",
    )
    return event


def export_approved_if_enabled(document: Document) -> str:
    """JSON do documento aprovado no diretório de exportação, se o tenant ligou.

    Vale para todo documento aprovado, com ou sem despesa no ERP (antes ia junto do
    pedido de integração, que agora é só do processo de pagamento). Devolve o caminho
    gravado, ou "" quando desligado.
    """
    integration_settings = _integration_settings(document)
    if not integration_settings.approved_export_enabled:
        return ""
    tenant_slug = _current_tenant_slug()
    path = export_approved_document_json(
        document,
        _canonical_payload(document, tenant_slug),
        tenant_slug=tenant_slug,
        export_root=integration_settings.approved_export_dir or None,
        export_format=integration_settings.approved_export_format,
    )
    return str(path)


def _enqueue_erp_dispatch(document: Document, event: dict) -> None:
    job, created = enqueue(
        document,
        ProcessingJob.Step.ERP_DISPATCH,
        triggered_by="erp.integration.requested",
        payload=event,
    )
    if not created:
        # Já há um envio na fila ou em curso: o worker não reenvia (max_attempts=1),
        # e este pedido não cria outro.
        logger.warning(
            "erp_dispatch_already_active | document_id=%s | job_id=%s",
            document.id,
            job.id,
        )


def _canonical_payload(document: Document, tenant_slug: str) -> dict:
    extraction = getattr(document, "extraction_result", None)
    return {
        "document_id": str(document.id),
        "tenant_id": tenant_slug,
        "schema_id": extraction.schema_id if extraction else None,
        "schema_version": extraction.schema_version if extraction else None,
        "fields": extraction.fields if extraction else {},
        "source": {
            "channel": document.channel,
            "file_uri": document.file_uri,
            "raw_text_uri": document.raw_text_uri,
        },
    }


def _integration_settings(document: Document) -> IntegrationSettings:
    from documents.models import SETTINGS_SINGLETON_ID

    settings_obj, _ = IntegrationSettings.objects.get_or_create(
        id=SETTINGS_SINGLETON_ID,
        defaults={
            "approved_export_enabled": True,
            "approved_export_dir": settings.DOCUPARSE_APPROVED_EXPORT_DIR,
            "approved_export_format": IntegrationSettings.ExportFormat.JSON,
            "superlogica_mode": IntegrationSettings.SuperlogicaMode.DISABLED,
        },
    )
    return settings_obj


def current_integration_settings() -> IntegrationSettings:
    """Configurações de integração do tenant atual (cria o registro se não existir)."""
    return _integration_settings(None)


def idempotency_key_for(document: Document) -> str:
    return f"{_current_tenant_slug()}:{document.id}:erp:v1"


def ensure_pending_confirmation(document: Document) -> ERPIntegrationAttempt:
    """Tentativa aguardando o analista. Não publica nada nem fala com o ERP.

    Uma tentativa já enviada ou em andamento não é mexida; uma falha ou simulação
    anterior volta a aguardar a confirmação.
    """
    attempt, created = ERPIntegrationAttempt.objects.get_or_create(
        idempotency_key=idempotency_key_for(document),
        defaults={
            "document": document,
            "connector": "superlogica",
            "status": ERPIntegrationAttempt.Status.PENDING_CONFIRMATION,
            "request_payload": _canonical_payload(document, _current_tenant_slug()),
        },
    )
    if not created and attempt.status in (
        ERPIntegrationAttempt.Status.FAILED,
        ERPIntegrationAttempt.Status.DRY_RUN,
    ):
        attempt.status = ERPIntegrationAttempt.Status.PENDING_CONFIRMATION
        attempt.save(update_fields=["status", "updated_at"])
    return attempt
