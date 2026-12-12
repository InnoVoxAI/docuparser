"""Consultas de leitura ao ERP antes de lançar: fornecedor e despesa já existente."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from erp_import.sources.superlogica import SuperlogicaClient

from erp_export import payload
from erp_export.draft import ExpenseDraft, Installment
from erp_export.errors import ExportError
from erp_export.lookup import erp_date, find_existing_expense, resolve_supplier

from .helpers import (
    CONDOMINIUM_ERP_ID,
    OTHER_CNPJ,
    SUPPLIER_CNPJ,
    FakeResponse,
    FakeSession,
)

DUE = date(2026, 7, 20)


def reader(session: FakeSession) -> SuperlogicaClient:
    return SuperlogicaClient(
        "app",
        "acc",
        "https://sandbox.erp.test/v2/condor",
        session=session,
        pause=0,
        sleep=lambda s: None,
    )


def draft(amount="1000.00", due=DUE, tax_id=SUPPLIER_CNPJ) -> ExpenseDraft:
    return ExpenseDraft(
        document_id="d1",
        kind="boleto",
        condominium_external_id=CONDOMINIUM_ERP_ID,
        condominium_name="Edifício",
        chart_external_id="77",
        account_code="2.1.02",
        account_name="Manutenção",
        supplier_tax_id=tax_id,
        supplier_name="Fornecedor",
        amount=Decimal(amount),
        installments=[Installment(Decimal(amount), due)],
    )


def expense(
    expense_id="1",
    tax_id=SUPPLIER_CNPJ,
    amount="1000.00",
    due="07/20/2026 00:00:00",
    issued="07/10/2026 00:00:00",
):
    # Formato real: uma linha por parcela; a apropriação traz a fração (1.0 = 100%).
    return {
        "id_despesa_des": expense_id,
        "id_parcela_pdes": f"p{expense_id}",
        "st_cpf_con": tax_id,
        "vl_valor_pdes": amount,
        "apropriacao": [{"st_conta_cont": "2.1.02", "vl_valor_apro": "1.00000000000"}],
        "dt_vencimento_pdes": due,
        "dt_despesa_des": issued,
    }


def pages(*pages_):
    """Rota de despesas paginada: cada chamada devolve a próxima página; depois, vazio."""
    queue = list(pages_)

    def handler(**kwargs):
        return FakeResponse(200, queue.pop(0) if queue else [])

    return handler


def lookup(rows, **kw):
    session = FakeSession({("GET", "despesas"): pages(rows)})
    return find_existing_expense(reader(session), draft(**kw)), session


def test_supplier_is_resolved_by_tax_id():
    row = {
        payload.SUPPLIER_ID_KEY: "321",
        payload.SUPPLIER_TAX_ID_KEYS[0]: "12.345.678/0001-95",
        payload.SUPPLIER_NAME_KEY: "FORNECEDOR LTDA",
    }
    session = FakeSession({("GET", "fornecedores"): [row]})
    assert resolve_supplier(reader(session), SUPPLIER_CNPJ) == ("321", "FORNECEDOR LTDA")
    assert session.calls[0]["params"] == {payload.SUPPLIER_SEARCH_PARAM: SUPPLIER_CNPJ}


def test_supplier_not_registered_blocks_with_an_actionable_message():
    other = {payload.SUPPLIER_ID_KEY: "9", payload.SUPPLIER_TAX_ID_KEYS[0]: OTHER_CNPJ}
    session = FakeSession({("GET", "fornecedores"): [other]})
    with pytest.raises(ExportError) as raised:
        resolve_supplier(reader(session), SUPPLIER_CNPJ)
    assert raised.value.code == "supplier_not_found"
    assert raised.value.retryable is False
    assert "Cadastre o fornecedor" in raised.value.message


def test_lookup_only_reads():
    _, session = lookup([expense()])
    assert set(session.methods()) == {"GET"}


def test_finds_the_same_supplier_amount_and_due_date():
    found, _ = lookup([expense("77")])
    assert found == "77"


def test_matches_when_the_erp_has_the_date_only_in_the_expense_date_field():
    row = expense("78", due="", issued="07/20/2026 00:00:00")
    found, _ = lookup([row])
    assert found == "78"


def test_the_allocation_share_is_not_taken_as_the_amount():
    # Despesa real de R$ 1,23: a apropriação diz 1.0 (100%), o valor está na parcela.
    found, _ = lookup([expense("79", amount="1000.00")])
    assert found == "79"
    row = expense("80", amount="1.00")
    row["apropriacao"][0]["vl_valor_apro"] = "1000.00"
    found, _ = lookup([row])
    assert found is None


def test_supplier_matches_on_either_tax_id_field():
    # O recebedor pode ser outro; o CNPJ do fornecedor vem em `st_cpf_con`.
    row = expense("81")
    row["st_cpfcnpjrecebedor_con"] = OTHER_CNPJ
    found, _ = lookup([row])
    assert found == "81"


def test_each_installment_is_matched_by_its_own_value_and_due_date():
    parts = [
        Installment(Decimal("600.00"), date(2026, 7, 20)),
        Installment(Decimal("400.00"), date(2026, 8, 20)),
    ]
    second = expense("82", amount="400.00", due="08/20/2026 00:00:00", issued="")
    session = FakeSession({("GET", "despesas"): pages([second])})
    multi = ExpenseDraft(**{**draft().__dict__, "amount": Decimal("1000.00"), "installments": parts})
    assert find_existing_expense(reader(session), multi) == "82"


@pytest.mark.parametrize(
    "row",
    [
        expense(tax_id=OTHER_CNPJ),
        expense(amount="1000.50"),
        expense(due="08/21/2026", issued="08/21/2026"),
    ],
    ids=["outro fornecedor", "outro valor", "outro vencimento"],
)
def test_does_not_confuse_a_similar_but_different_expense(row):
    found, _ = lookup([row])
    assert found is None


def test_a_recurring_expense_of_another_month_is_not_a_duplicate():
    # Mesmo fornecedor e mesmo valor, mas de outro mês.
    found, _ = lookup([expense("80", due="06/20/2026", issued="06/20/2026")])
    assert found is None


def test_reads_further_pages_until_it_finds_the_expense():
    session = FakeSession(
        {("GET", "despesas"): pages([expense("1", amount="1.00")], [expense("2")])}
    )
    assert find_existing_expense(reader(session), draft()) == "2"
    assert len(session.calls) == 2


def test_stops_when_the_api_ignores_the_page_parameter():
    same = [expense("1", amount="1.00")]
    calls = []

    def handler(**kwargs):
        calls.append(1)
        return FakeResponse(200, same)

    session = FakeSession({("GET", "despesas"): handler})
    assert find_existing_expense(reader(session), draft()) is None
    assert len(calls) == 2  # a segunda página não trouxe id novo


def test_query_is_scoped_to_the_condominium_and_a_date_window():
    _, session = lookup([expense()])
    params = session.calls[0]["params"]
    assert params["idCondominio"] == CONDOMINIUM_ERP_ID
    assert params["dtInicio"] < "2026-07-20" < params["dtFim"]


def test_erp_dates_are_read_month_first():
    # O Superlógica devolve `MM/DD/AAAA 00:00:00` (verificado em 2026-12-02).
    assert erp_date("08/15/2025 00:00:00") == date(2025, 8, 15)
    # Ambígua: lida como 1º de novembro, nunca 11 de janeiro.
    assert erp_date("11/01/2026") == date(2026, 11, 1)
    assert erp_date("2026-07-20") == date(2026, 7, 20)
    assert erp_date("") is None
    assert erp_date("15/08/2025") is None  # dia primeiro não é o formato do ERP


def test_an_ambiguous_date_is_not_matched_day_first():
    # 07/01 é 1º de julho; o vencimento procurado é 7 de janeiro.
    found, _ = lookup([expense("81", due="07/01/2026", issued="")], due=date(2026, 1, 7))
    assert found is None
    found, _ = lookup([expense("82", due="01/07/2026", issued="")], due=date(2026, 1, 7))
    assert found == "82"
