"""Aprovação automática de documentos e de processos de pagamento.

Ligada por tenant em `ApprovalSettings`. O critério é a confiança geral da
extração (`ExtractionResult.confidence`, 0-1) de pelo menos
`AUTO_APPROVAL_MIN_CONFIDENCE`. A aprovação segue o mesmo caminho da manual: grava
uma `ValidationDecision` (ou a decisão do processo) em nome do usuário de sistema
`AUTO_APPROVAL_USERNAME`, para a auditoria mostrar que ninguém abriu o documento.
"""

from __future__ import annotations

import logging

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q

from documents.models import (
    AUTO_APPROVAL_MIN_CONFIDENCE,
    SETTINGS_SINGLETON_ID,
    ApprovalSettings,
    Document,
    DocumentStatusChanged,
    ExtractionResult,
    PaymentProcess,
    ValidationDecision,
)

logger = logging.getLogger(__name__)

AUTO_APPROVAL_USERNAME = "aprovacao-automatica"

# Status de um documento que já passou pela validação (aprovado, com ou sem ERP).
APPROVED_STATUSES = frozenset(
    {
        Document.Status.APPROVED,
        Document.Status.ERP_INTEGRATION_REQUESTED,
        Document.Status.ERP_SENT,
        Document.Status.ERP_FAILED,
    }
)


def current_approval_settings() -> ApprovalSettings:
    config, _ = ApprovalSettings.objects.get_or_create(id=SETTINGS_SINGLETON_ID)
    return config


def auto_approval_user():
    """Usuário de sistema que assina as decisões automáticas. Não faz login."""
    User = get_user_model()
    user, created = User.objects.get_or_create(
        username=AUTO_APPROVAL_USERNAME, defaults={"is_active": False}
    )
    if created:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    return user


def _confidence_of(document: Document) -> float | None:
    return (
        ExtractionResult.objects.filter(document=document)
        .values_list("confidence", flat=True)
        .first()
    )


def meets_confidence(document: Document) -> bool:
    confidence = _confidence_of(document)
    return confidence is not None and confidence >= AUTO_APPROVAL_MIN_CONFIDENCE


def auto_approve_document(document: Document) -> bool:
    """Aprova o documento se a opção estiver ligada e a confiança bastar.

    Só age sobre documento em `VALIDATION_PENDING`; a trava evita aprovar por cima
    de uma decisão do operador tomada no mesmo instante. Devolve se aprovou.
    """
    if not current_approval_settings().auto_approve_documents:
        return False
    confidence = _confidence_of(document)
    if confidence is None or confidence < AUTO_APPROVAL_MIN_CONFIDENCE:
        return False

    user = auto_approval_user()
    try:
        with transaction.atomic():
            document.lock_expecting(Document.Status.VALIDATION_PENDING)
            ValidationDecision.objects.create(
                document=document,
                decided_by=user,
                decision=ValidationDecision.Decision.APPROVED,
                notes=(
                    f"Aprovação automática: confiança de {confidence:.0%} "
                    f"(mínimo de {AUTO_APPROVAL_MIN_CONFIDENCE:.0%})."
                ),
            )
            document.transition_to(Document.Status.APPROVED)
    except DocumentStatusChanged:
        return False

    # Fora da transação: em mock/disabled isto publica o pedido de integração.
    from documents.services.erp_flow import prepare_after_approval

    prepare_after_approval(document)
    logger.info(
        "document_auto_approved",
        extra={"document_id": str(document.id), "confidence": confidence},
    )
    return True


def _process_ready(process: PaymentProcess) -> bool:
    documents = [process.invoice, *process.boletos.all()]
    if len(documents) < 2:
        return False
    return all(
        doc.status in APPROVED_STATUSES and meets_confidence(doc) for doc in documents
    )


def auto_confirm_payments(document: Document) -> list[PaymentProcess]:
    """Confirma os processos pendentes do documento que já cumprem o critério.

    Só processos sugeridos pelo matching (`AUTOMATIC`); os montados à mão seguem
    esperando o operador. Devolve os processos confirmados.
    """
    if not current_approval_settings().auto_approve_payments:
        return []
    from documents.services.payment_processes import (
        PaymentProcessError,
        confirm_process,
    )

    pending = (
        PaymentProcess.objects.filter(
            status=PaymentProcess.Status.PENDING,
            origin=PaymentProcess.Origin.AUTOMATIC,
        )
        .filter(Q(invoice=document) | Q(boletos=document))
        .select_related("invoice")
        .distinct()
    )
    confirmed: list[PaymentProcess] = []
    user = None
    for process in pending:
        if not _process_ready(process):
            continue
        user = user or auto_approval_user()
        try:
            confirmed.append(confirm_process(process.id, user))
        except PaymentProcessError as exc:
            logger.info(
                "payment_auto_confirm_skipped",
                extra={"process_id": str(process.id), "code": exc.code},
            )
    return confirmed


def auto_approve_document_safely(document: Document) -> bool:
    """Versão para o pipeline: uma falha aqui deixa o documento para o operador."""
    try:
        return auto_approve_document(document)
    except Exception:
        logger.error(
            "document_auto_approval_failed",
            exc_info=True,
            extra={"document_id": str(document.id)},
        )
        return False


def auto_confirm_payments_safely(document: Document) -> list[PaymentProcess]:
    try:
        return auto_confirm_payments(document)
    except Exception:
        logger.error(
            "payment_auto_confirm_failed",
            exc_info=True,
            extra={"document_id": str(document.id)},
        )
        return []
