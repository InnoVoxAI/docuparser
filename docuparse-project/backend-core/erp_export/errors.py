"""Erros do lançamento no ERP.

Cada erro traz um código estável (para a tela e para os testes) e uma mensagem em
português para o analista. A mensagem nunca carrega corpo de requisição ou de
resposta do ERP.
"""

from __future__ import annotations

from typing import Any

# O que o analista corrige para resolver o erro (a tela leva até lá).
FIX_FIELDS = "fields"  # campos extraídos do documento em `document_id`
FIX_CONDOMINIUM = "condominium"  # o condomínio do documento
FIX_LEDGER_ACCOUNT = "ledger_account"  # a conta classificada
FIX_ERP_LINK = "erp_link"  # cadastro ligado ao Superlógica (importação), não o documento
FIX_PAYMENT_PROCESS = "payment_process"  # confirmar o processo de pagamento da nota
FIX_NONE = "none"  # nada a corrigir no documento


class ExportError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        outcome_unknown: bool = False,
        fix: str = FIX_NONE,
        fields: tuple[str, ...] = (),
        document_id: str = "",
        related_document_ids: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        # Onde está o problema: um erro da nota pode vir de um boleto do processo,
        # por isso o documento vem junto dos nomes dos campos.
        self.fix = fix
        self.fields = tuple(fields)
        self.document_id = document_id
        self.related_document_ids = tuple(related_document_ids)
        # Vale tentar de novo sem o analista mexer no documento (rede, 5xx).
        self.retryable = retryable
        # O ERP pode ter aceitado o pedido mesmo sem responder: antes de reenviar,
        # é preciso consultar o ERP (reconciliação), nunca reenviar às cegas.
        self.outcome_unknown = outcome_unknown

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "outcome_unknown": self.outcome_unknown,
            **self.location(),
        }

    def location(self) -> dict[str, Any]:
        """Código, mensagem e onde corrigir: o que a conferência devolve à tela."""
        return {
            "code": self.code,
            "message": self.message,
            "fix": self.fix,
            "fields": list(self.fields),
            "document_id": self.document_id,
            "related_document_ids": list(self.related_document_ids),
        }


class DraftInvalid(Exception):
    """O documento não tem o que o ERP exige. Reúne todos os problemas de uma vez."""

    def __init__(self, errors: list[ExportError]) -> None:
        super().__init__("; ".join(error.message for error in errors))
        self.errors = errors
