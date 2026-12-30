"""Consultas ao Superlógica antes de lançar: fornecedor e despesa já existente.

Só usa o `SuperlogicaClient`, que faz apenas GET. O formato da resposta de
`despesas` (id, CNPJ do recebedor, apropriações, datas) é o que a importação já lê e
foi verificado; o de fornecedores é hipótese (ver `payload.py`).
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from condominiums.tax_ids import normalize_tax_id

from erp_export import payload
from erp_export.draft import ExpenseDraft
from erp_export.errors import ExportError
from erp_export.payload import Supplier

PAGE_SIZE = 50
MAX_PAGES = 20
# Folga ao redor das datas da despesa ao procurar uma já lançada.
SEARCH_MARGIN_DAYS = 45
_ONE_CENT = Decimal("0.01")


class Reader(Protocol):
    def get(self, path: str, params: dict[str, Any] | None = None) -> list[Any]: ...


def _text(row: dict[str, Any], key: str) -> str:
    value = row.get(key)
    return str(value).strip() if value not in (None, "") else ""


def resolve_supplier(reader: Reader, tax_id: str) -> Supplier:
    """Fornecedor no ERP (id e nome cadastrado) pelo CNPJ ou CPF.

    Sem cadastro, o analista é avisado. O nome vem do ERP, não do documento: é o que o
    POST de despesa exige em `ST_NOME_CON`.
    """
    rows = reader.get(
        payload.SUPPLIER_LIST_PATH, {payload.SUPPLIER_SEARCH_PARAM: tax_id}
    )
    for row in rows:
        for key in payload.SUPPLIER_TAX_ID_KEYS:
            if normalize_tax_id(_text(row, key)) == tax_id:
                supplier_id = _text(row, payload.SUPPLIER_ID_KEY)
                if supplier_id:
                    return Supplier(supplier_id, _text(row, payload.SUPPLIER_NAME_KEY))
    raise ExportError(
        "supplier_not_found",
        "O fornecedor não está cadastrado no Superlógica. "
        "Cadastre o fornecedor no ERP e envie de novo.",
    )


def _installment_amount(row: dict[str, Any]) -> Decimal | None:
    """Valor da parcela da linha. Cada linha de `despesas` é uma parcela.

    Não usar `apropriacao[].vl_valor_apro`: é a fração da despesa em cada conta
    (1.0 = 100%), não um valor (verificado em 2026-12-02).
    """
    try:
        return Decimal(_text(row, "vl_valor_pdes"))
    except InvalidOperation:
        return None


def _supplier_matches(row: dict[str, Any], tax_id: str) -> bool:
    # O CNPJ do fornecedor fica em `st_cpf_con`; `st_cpfcnpjrecebedor_con` pode trazer
    # o de outro recebedor. Basta um dos dois bater.
    return any(
        normalize_tax_id(_text(row, key)) == tax_id
        for key in payload.SUPPLIER_TAX_ID_KEYS
    )


def erp_date(value: str) -> date | None:
    """Data como o Superlógica devolve na leitura de despesas: `MM/DD/AAAA 00:00:00`.

    Verificado em 2026-12-02 (ex. `08/15/2025`, `03/27/2024`): mês primeiro, como no
    envio. Não é a data brasileira do documento extraído, por isso não usa
    `draft.parse_date`.
    """
    iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})", value)
    us = re.match(r"^(\d{2})/(\d{2})/(\d{4})", value)
    try:
        if iso:
            return date(int(iso[1]), int(iso[2]), int(iso[3]))
        if us:
            return date(int(us[3]), int(us[1]), int(us[2]))
    except ValueError:
        return None
    return None


def _expense_dates(row: dict[str, Any]) -> set[date]:
    return {
        parsed
        for key in ("dt_vencimento_pdes", "dt_despesa_des")
        if (parsed := erp_date(_text(row, key))) is not None
    }


def find_existing_expense(reader: Reader, draft: ExpenseDraft) -> str | None:
    """Id da despesa que já parece ser esta: mesmo fornecedor e uma parcela com o
    mesmo valor e vencimento.

    Valor e fornecedor iguais sozinhos não bastam (despesa mensal de mesmo valor),
    por isso o vencimento também precisa bater.
    """
    dates = [i.due_date for i in draft.installments]
    start = min(dates) - timedelta(days=SEARCH_MARGIN_DAYS)
    end = max(dates) + timedelta(days=SEARCH_MARGIN_DAYS)

    seen: set[str] = set()
    for page in range(1, MAX_PAGES + 1):
        rows = reader.get(
            "despesas",
            {
                "idCondominio": draft.condominium_external_id,
                "dtInicio": start.isoformat(),
                "dtFim": end.isoformat(),
                "itensPorPagina": PAGE_SIZE,
                "pagina": page,
            },
        )
        # Cada linha é uma parcela: o progresso da paginação é medido pelo id da parcela.
        ids = {
            _text(row, "id_parcela_pdes") or _text(row, "id_despesa_des") for row in rows
        }
        # Página vazia é o fim; página sem id novo indica que a API ignorou `pagina`.
        if not ids - seen:
            return None
        seen |= ids
        for row in rows:
            if not _supplier_matches(row, draft.supplier_tax_id):
                continue
            amount = _installment_amount(row)
            if amount is None:
                continue
            row_dates = _expense_dates(row)
            for installment in draft.installments:
                if (
                    abs(amount - installment.amount) <= _ONE_CENT
                    and installment.due_date in row_dates
                ):
                    return _text(row, "id_despesa_des") or None
    return None
