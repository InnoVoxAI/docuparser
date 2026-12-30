"""Conferência local do documento contra o que a despesa do Superlógica exige.

Só leitura: reaproveita `build_draft` (banco local, nenhuma rede), não grava nada,
não cria `ERPIntegrationAttempt` e não chama o ERP. O que depende do ERP (fornecedor
cadastrado lá, despesa duplicada) fica de fora: passar aqui não garante que o ERP
aceite o lançamento.
"""

from __future__ import annotations

from typing import Any

from erp_export.draft import PAYMENT_PROCESS_MISSING, build_draft
from erp_export.errors import DraftInvalid

from documents.models import Document
from documents.services.erp_flow import corrections_allowed
from documents.services.payment_matching import document_kind

COMPLIANT = "compliant"
NON_COMPLIANT = "non_compliant"
# Não gera despesa própria: outro tipo de documento ou boleto coberto pela nota.
NOT_APPLICABLE = "not_applicable"

# Dados conferidos, só falta o processo de pagamento confirmado (match em Pagamentos):
# não é pendência do documento.
AWAITING_PAYMENT = "awaiting_payment"

_NOT_APPLICABLE_CODES = frozenset({"document_not_supported", "covered_by_invoice"})


def check_document(document: Document) -> dict[str, Any]:
    """Resultado da conferência, com todos os problemas e onde corrigir cada um."""
    result: dict[str, Any] = {
        "document_id": str(document.id),
        "kind": document_kind(document),
        "status": COMPLIANT,
        "errors": [],
        "summary": None,
        "can_correct": corrections_allowed(document),
    }
    try:
        result["summary"] = build_draft(document).summary()
    except DraftInvalid as invalid:
        result["errors"] = [error.location() for error in invalid.errors]
        codes = {error.code for error in invalid.errors}
        if codes <= _NOT_APPLICABLE_CODES:
            result["status"] = NOT_APPLICABLE
        elif codes == {PAYMENT_PROCESS_MISSING}:
            result["status"] = AWAITING_PAYMENT
        else:
            result["status"] = NON_COMPLIANT
    return result
