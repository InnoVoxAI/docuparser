"""Lançamento da despesa no ERP: quando enviar, reenviar e ver o estado.

A despesa é do processo de pagamento confirmado (nota fiscal + boletos), e quem a
carrega é a nota: a tentativa, a chave de idempotência e o status de ERP são os da
nota; os boletos do processo seguem o estado dela. Nada vai ao ERP documento a
documento:

- aprovar um documento só confere os campos; se ele completa um processo já
  confirmado, a despesa sai;
- confirmar o match em Pagamentos envia a despesa se todos os documentos do processo
  já estão aprovados;
- um boleto sem processo confirmado e uma nota sem match nunca vão sozinhos.

Despesa com pendência não sai: fica aguardando a correção, e o analista envia pelo
painel do ERP. Falha retentável volta pelo reenvio.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from django.db.models import Q
from django.utils import timezone as dj_timezone
from events import ERPSendConfirmedEvent, ERPSendRetriedEvent

from documents.models import (
    Document,
    DocumentEvent,
    ERPIntegrationAttempt,
    PaymentProcess,
)
from documents.services import erp_retry
from documents.services.erp_publisher import (
    current_integration_settings,
    ensure_pending_confirmation,
    export_approved_if_enabled,
    idempotency_key_for,
    publish_erp_integration_requested,
)

Status = ERPIntegrationAttempt.Status
EVENT_SOURCE = "backend-core"

# Estados mostrados ao analista.
STATE_NONE = "none"
STATE_AWAITING = "awaiting_confirmation"
STATE_BLOCKED = "blocked"
STATE_SENDING = "sending"
STATE_SENT = "sent"
STATE_FAILED = "failed"
STATE_DRY_RUN = "dry_run"
# Aprovado, mas a despesa espera o processo de pagamento: o match confirmado em
# Pagamentos e todos os documentos dele aprovados.
STATE_AWAITING_PAYMENT = "awaiting_payment"

# Documento que já passou pela validação (aprovado, com ou sem ERP).
_VALIDATED_STATUSES = frozenset(
    {
        Document.Status.APPROVED,
        Document.Status.ERP_INTEGRATION_REQUESTED,
        Document.Status.ERP_SENT,
        Document.Status.ERP_FAILED,
    }
)

_STATE_BY_STATUS = {
    Status.PENDING_CONFIRMATION: STATE_AWAITING,
    Status.REQUESTED: STATE_SENDING,
    Status.SENT: STATE_SENT,
    Status.FAILED: STATE_FAILED,
    Status.DRY_RUN: STATE_DRY_RUN,
}


class ErpFlowError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 409,
        errors: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.errors = errors or []


def confirmed_process_of(document: Document) -> PaymentProcess | None:
    """Processo de pagamento confirmado do documento (como nota ou como boleto)."""
    return (
        PaymentProcess.objects.filter(status=PaymentProcess.Status.CONFIRMED)
        .filter(Q(invoice=document) | Q(boletos=document))
        .select_related("invoice")
        .distinct()
        .first()
    )


def process_ready(process: PaymentProcess) -> bool:
    """A nota e todos os boletos já passaram pela validação."""
    boletos = list(process.boletos.all())
    documents = [process.invoice, *boletos]
    return bool(boletos) and all(
        doc.status in _VALIDATED_STATUSES for doc in documents
    )


def _covering_invoice(document: Document) -> Document | None:
    """A nota que lança a despesa deste boleto, se ele está num processo confirmado."""
    process = confirmed_process_of(document)
    if process is None or process.invoice_id == document.id:
        return None
    return process.invoice


def send_process_if_ready(process: PaymentProcess) -> bool:
    """Envia a despesa do processo se ele está pronto e ainda não foi enviado.

    Devolve se pediu o envio. Despesa com pendência fica aguardando a correção (o
    analista envia pelo painel); tentativa já em andamento, enviada, com falha ou
    simulada segue pelo caminho dela (reenvio ou novo envio manual).
    """
    process.refresh_from_db()
    if process.status != PaymentProcess.Status.CONFIRMED or not process_ready(process):
        return False
    invoice = Document.objects.get(pk=process.invoice_id)
    attempt = _attempt(invoice)
    if attempt is not None and attempt.status != Status.PENDING_CONFIRMATION:
        return False
    _summary, errors = _draft_info(invoice)
    if errors:
        ensure_pending_confirmation(invoice)
        return False
    publish_erp_integration_requested(invoice)
    return True


def prepare_after_approval(document: Document) -> None:
    """Chamado na aprovação: exporta o JSON (se ligado) e, se o documento completa um
    processo de pagamento confirmado, envia a despesa. Sozinho, nada vai ao ERP."""
    export_approved_if_enabled(document)
    process = confirmed_process_of(document)
    if process is not None:
        send_process_if_ready(process)


def erp_states_for(document_ids: list) -> dict[Any, str]:
    """Estado do ERP de vários documentos numa consulta só (listagens)."""
    wanted = set(document_ids)
    # Boleto de processo confirmado: o estado é o da nota, que lança a despesa.
    invoice_of: dict[Any, Any] = {}
    covering = PaymentProcess.objects.filter(
        status=PaymentProcess.Status.CONFIRMED, boletos__in=wanted
    ).prefetch_related("boletos")
    for process in covering.distinct():
        for boleto in process.boletos.all():
            if boleto.pk in wanted:
                invoice_of[boleto.pk] = process.invoice_id

    owners = wanted | set(invoice_of.values())
    by_owner: dict[Any, str] = {}
    attempts = ERPIntegrationAttempt.objects.filter(document_id__in=owners)
    for attempt in attempts.order_by("created_at"):
        by_owner[attempt.document_id] = state_of(attempt)

    states: dict[Any, str] = {}
    for document_id in wanted:
        owner = invoice_of.get(document_id, document_id)
        if owner in by_owner:
            states[document_id] = by_owner[owner]
    return states


def _attempt(document: Document) -> ERPIntegrationAttempt | None:
    return document.erp_attempts.order_by("-created_at").first()


def state_of(attempt: ERPIntegrationAttempt | None) -> str:
    """Estado barato (sem montar a despesa), para listagens."""
    return _STATE_BY_STATUS.get(attempt.status, STATE_NONE) if attempt else STATE_NONE


def _retry_info(attempt: ERPIntegrationAttempt) -> dict[str, Any]:
    payload = attempt.response_payload or {}
    retryable = bool(payload.get("retryable"))
    exhausted = retryable and attempt.retry_count >= erp_retry.MAX_ATTEMPTS
    waiting = (
        retryable
        and not exhausted
        and attempt.next_retry_at is not None
        and attempt.next_retry_at > dj_timezone.now()
    )
    return {
        "retryable": retryable,
        "exhausted": exhausted,
        "can_retry": retryable and not exhausted and not waiting,
        "next_retry_at": attempt.next_retry_at.isoformat()
        if attempt.next_retry_at
        else None,
    }


def _draft_info(
    document: Document,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    from erp_export.draft import build_draft
    from erp_export.errors import DraftInvalid

    try:
        return build_draft(document).summary(), []
    except DraftInvalid as invalid:
        return None, [error.location() for error in invalid.errors]


def corrections_allowed(document: Document) -> bool:
    """Condomínio, conta e campos ainda podem ser corrigidos?

    Sim enquanto nada foi enviado ao ERP: antes da decisão, aprovado aguardando
    confirmação, simulação (dry-run) ou falha que pede correção. Não depois de
    rejeitado, durante o envio, depois de enviado, nem numa falha retentável (o ERP
    pode ter aceitado; reenvia-se o mesmo conteúdo).
    """
    if document.status == Document.Status.REJECTED:
        return False
    # O boleto do processo é parcela da despesa da nota: trava junto com ela.
    invoice = _covering_invoice(document)
    if invoice is not None:
        return corrections_allowed(invoice)
    attempt = _attempt(document)
    if attempt is None:
        return document.status not in (
            Document.Status.ERP_INTEGRATION_REQUESTED,
            Document.Status.ERP_SENT,
        )
    if attempt.status in (Status.PENDING_CONFIRMATION, Status.DRY_RUN):
        return True
    if attempt.status == Status.FAILED:
        return not (attempt.response_payload or {}).get("retryable")
    return False


def erp_detail(document: Document) -> dict[str, Any]:
    """Estado completo do lançamento, para a tela de detalhe do documento.

    Boleto de processo confirmado mostra a despesa da nota (`invoice_id`), sem ações:
    quem envia é a nota.
    """
    invoice = _covering_invoice(document)
    if invoice is not None:
        detail = erp_detail(invoice)
        detail.update(
            {
                "invoice_id": str(invoice.id),
                "can_confirm": False,
                "can_retry": False,
                "can_correct": corrections_allowed(document),
            }
        )
        return detail

    config = current_integration_settings()
    attempt = _attempt(document)
    state = state_of(attempt)
    process = confirmed_process_of(document)
    ready = process is not None and process_ready(process)
    waiting = attempt is None or attempt.status == Status.PENDING_CONFIRMATION
    if waiting and document.status == Document.Status.APPROVED:
        state = STATE_AWAITING if ready else STATE_AWAITING_PAYMENT

    detail: dict[str, Any] = {
        "state": state,
        "mode": config.superlogica_mode,
        "dry_run": bool(config.superlogica_dry_run),
        "confirmation_required": False,
        "summary": None,
        "errors": [],
        "reason": "",
        "code": "",
        "attempts": attempt.retry_count if attempt else 0,
        "max_attempts": erp_retry.MAX_ATTEMPTS,
        "retryable": False,
        "exhausted": False,
        "can_retry": False,
        "next_retry_at": None,
        "external_id": attempt.external_id if attempt else "",
        "can_confirm": False,
        "can_correct": corrections_allowed(document),
        "invoice_id": "",
        "attachments": None,
    }
    if state in (STATE_AWAITING, STATE_DRY_RUN, STATE_FAILED):
        detail["summary"], detail["errors"] = _draft_info(document)
        if detail["errors"] and state == STATE_AWAITING:
            detail["state"] = STATE_BLOCKED
    if attempt and attempt.status == Status.FAILED:
        payload = attempt.response_payload or {}
        detail["reason"] = payload.get("reason", "")
        detail["code"] = payload.get("code", "")
        detail.update(_retry_info(attempt))
    if attempt and attempt.status == Status.SENT:
        detail["attachments"] = (attempt.response_payload or {}).get("attachments")

    # Envio manual: a despesa do processo pronto que ficou com pendência (já
    # corrigida), uma simulação, ou uma falha que pediu correção.
    detail["can_confirm"] = bool(
        ready
        and not detail["errors"]
        and (
            detail["state"] in (STATE_AWAITING, STATE_DRY_RUN)
            or (detail["state"] == STATE_FAILED and not detail["retryable"])
        )
    )
    return detail


def _record_decision(event_class, document: Document, user, attempt) -> None:
    """Grava quem confirmou (ou reenviou) e quando, no histórico do documento."""
    event = event_class(
        tenant_id=_tenant_slug(),
        document_id=document.id,
        correlation_id=document.correlation_id,
        source=EVENT_SOURCE,
        occurred_at=datetime.now(timezone.utc),
        data={
            "idempotency_key": attempt.idempotency_key,
            "connector": attempt.connector or "superlogica",
            "confirmed_by": user.get_username(),
        },
    )
    DocumentEvent.objects.create(
        event_id=event.event_id,
        document=document,
        event_type=event.event_type,
        event_version=event.event_version,
        correlation_id=event.correlation_id,
        source=event.source,
        occurred_at=event.occurred_at,
        payload=event.model_dump(mode="json"),
    )


def _tenant_slug() -> str:
    from django.db import connection

    tenant = getattr(connection, "tenant", None)
    return getattr(tenant, "slug", "") or connection.schema_name


def _require_sendable_document(document: Document) -> None:
    if document.status not in (Document.Status.APPROVED, Document.Status.ERP_FAILED):
        raise ErpFlowError(
            "not_approved",
            "Só um documento aprovado, ou com falha no envio, pode ser enviado ao ERP.",
        )


def confirm_send(document: Document, user) -> dict[str, Any]:
    """O analista envia a despesa do processo pela nota: depois de corrigir uma
    pendência, de uma simulação ou de uma falha que pediu correção. O primeiro envio
    é automático (match confirmado com tudo aprovado)."""
    if _covering_invoice(document) is not None:
        raise ErpFlowError(
            "covered_by_invoice",
            "A despesa deste boleto é lançada pela nota fiscal do processo de pagamento.",
        )
    process = confirmed_process_of(document)
    if process is None:
        raise ErpFlowError(
            "payment_process_missing",
            "Só o processo de pagamento vai ao Superlógica: confirme o match da nota "
            "fiscal com os boletos em Pagamentos.",
        )
    if not process_ready(process):
        raise ErpFlowError(
            "documents_pending",
            "A nota fiscal e todos os boletos do processo precisam estar aprovados.",
        )
    attempt = _attempt(document)
    if attempt and attempt.status == Status.SENT:
        raise ErpFlowError("already_sent", "Esta despesa já foi enviada ao ERP.")
    if attempt and attempt.status == Status.REQUESTED:
        raise ErpFlowError("in_progress", "O envio ao ERP já está em andamento.")
    if (
        attempt
        and attempt.status == Status.FAILED
        and (attempt.response_payload or {}).get("retryable")
    ):
        raise ErpFlowError(
            "use_retry",
            "Esta falha pode ser repetida: use o reenvio, não a confirmação.",
        )
    _require_sendable_document(document)

    summary, errors = _draft_info(document)
    if errors:
        raise ErpFlowError(
            "invalid",
            "O documento ainda tem pendências para lançar no ERP.",
            status=422,
            errors=errors,
        )
    attempt = ensure_pending_confirmation(document)
    _record_decision(ERPSendConfirmedEvent, document, user, attempt)
    publish_erp_integration_requested(document)
    return erp_detail(Document.objects.get(pk=document.pk))


def retry_send(document: Document, user) -> dict[str, Any]:
    """Reenvio de uma falha retentável, respeitando a espera e o limite de tentativas."""
    attempt = _attempt(document)
    if attempt is None or attempt.status != Status.FAILED:
        raise ErpFlowError("no_failure", "Não há falha de envio para repetir.")
    info = _retry_info(attempt)
    if not info["retryable"]:
        raise ErpFlowError(
            "not_retryable",
            "Esta falha pede correção do documento antes de enviar de novo.",
        )
    if info["exhausted"]:
        raise ErpFlowError(
            "exhausted",
            f"As {erp_retry.MAX_ATTEMPTS} tentativas se esgotaram. Procure o suporte.",
        )
    if not info["can_retry"]:
        raise ErpFlowError(
            "wait",
            "Aguarde um pouco antes de tentar de novo.",
        )
    _require_sendable_document(document)
    _record_decision(ERPSendRetriedEvent, document, user, attempt)
    publish_erp_integration_requested(document)
    return erp_detail(Document.objects.get(pk=document.pk))


__all__ = [
    "ErpFlowError",
    "confirm_send",
    "confirmed_process_of",
    "corrections_allowed",
    "erp_detail",
    "erp_states_for",
    "idempotency_key_for",
    "prepare_after_approval",
    "process_ready",
    "retry_send",
    "send_process_if_ready",
    "state_of",
]
