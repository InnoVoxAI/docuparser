"""Corpo do POST de despesa conforme a documentação pública do Superlógica."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from erp_export import payload
from erp_export.draft import ExpenseDraft, Installment

SUPPLIER = payload.Supplier("321", "FORNECEDOR LTDA")


def draft(kind="boleto", installments=None, **kw) -> ExpenseDraft:
    installments = installments or [Installment(Decimal("1000"), date(2026, 7, 20))]
    base = dict(
        document_id="d1",
        kind=kind,
        condominium_external_id="501",
        condominium_name="Edifício",
        chart_external_id="77",
        account_code="2.1.02",
        account_name="Manutenção",
        supplier_tax_id="12345678000195",
        supplier_name="Fornecedor do documento",
        amount=sum((i.amount for i in installments), Decimal("0")),
        installments=installments,
        document_number="B-1",
    )
    return ExpenseDraft(**{**base, **kw})


def test_single_expense_has_every_required_field_as_flat_form_fields():
    body = payload.build_expense_body(draft(), SUPPLIER)
    assert body == {
        "ID_CONDOMINIO_COND": "501",
        "ST_NOME_CON": "FORNECEDOR LTDA",
        "ID_CONTATO_CON": "321",
        "DT_VENCIMENTOPRIMEIRAPARCELA": "07/20/2026",
        "ID_FORMA_PAG": payload.PAYMENT_BOLETO,
        "FL_ACAO_IMPRESSAO": payload.PRINT_ONLY_REGISTER,
        "DT_DESPESA_DES": "07/20/2026",
        "ST_DOCUMENTO_DES": "B-1",
        "APROPRIACAO[0][ST_CONTA_CONT]": "2.1.02",
        "APROPRIACAO[0][ST_DESCRICAO_CONT]": "2.1.02 Manutenção",
        "APROPRIACAO[0][VL_VALOR_PDES]": "1000.00",
    }
    assert all(isinstance(value, str) for value in body.values())


def test_invoice_sends_its_issue_date_type_and_description():
    body = payload.build_expense_body(
        draft("invoice", issue_date=date(2026, 7, 1), description="Serviço"), SUPPLIER
    )
    assert body["DT_DESPESA_DES"] == "07/01/2026"
    assert body["ID_TIPO_DOC"] == payload.DOC_TYPE_INVOICE
    assert body["APROPRIACAO[0][ST_COMPLEMENTO_APRO]"] == "Serviço"


def test_installments_are_listed_only_when_there_is_more_than_one():
    parts = [
        Installment(Decimal("600"), date(2026, 7, 20)),
        Installment(Decimal("400"), date(2026, 8, 20)),
    ]
    body = payload.build_expense_body(draft(installments=parts), SUPPLIER)
    assert body["NM_PARCELAS"] == "2"
    assert body["DT_VENCIMENTOPRIMEIRAPARCELA"] == "07/20/2026"
    assert body["DESPESA_PARCELA[1][DT_VENCIMENTO_PDES]"] == "08/20/2026"
    assert body["DESPESA_PARCELA[1][VL_VALOR_PDES]"] == "400.00"
    assert body["DESPESA_PARCELA[0][ID_FAVORECIDO_CON]"] == "321"
    assert body["APROPRIACAO[0][VL_VALOR_PDES]"] == "1000.00"


def test_the_contract_stays_unverified_until_a_test_expense_is_accepted():
    assert payload.CONTRACT_VERIFIED is False
