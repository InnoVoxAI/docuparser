"""Montagem e validação da despesa: cada regra tem a sua mensagem."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from accounting.models import ChartOfAccounts, LedgerAccount
from django.test import TestCase
from documents.models import PaymentProcess

from erp_export.draft import build_draft, parse_date
from erp_export.errors import DraftInvalid

from .helpers import (
    CHART_ERP_ID,
    CONDOMINIUM_ERP_ID,
    SUPPLIER_CNPJ,
    boleto_fields,
    invoice_fields,
    make_document,
    make_tenant,
    make_world,
)


def codes(invalid: DraftInvalid) -> list[str]:
    return [error.code for error in invalid.errors]


def confirmed_process(invoice, *boletos):
    process = PaymentProcess.objects.create(
        invoice=invoice, status=PaymentProcess.Status.CONFIRMED
    )
    process.boletos.set(boletos)
    return process


class ParseDateTests(TestCase):
    def test_accepts_iso_and_brazilian_dates_and_rejects_garbage(self):
        assert parse_date("2026-07-20") == date(2026, 7, 20)
        assert parse_date("20/07/2026") == date(2026, 7, 20)
        assert parse_date("20/07/2026 10:30:00") == date(2026, 7, 20)
        assert parse_date("31/02/2026") is None
        assert parse_date("") is None
        assert parse_date(None) is None


class BoletoDraftTests(TestCase):
    def setUp(self):
        make_tenant("tenant-draft-boleto")
        self.world = make_world()

    def test_standalone_boleto_never_becomes_an_expense_on_its_own(self):
        document = make_document(self.world, boleto_fields())
        with pytest.raises(DraftInvalid) as raised:
            build_draft(document)
        assert codes(raised.value) == ["payment_process_missing"]
        assert raised.value.errors[0].fix == "payment_process"

    def test_boleto_that_belongs_to_a_confirmed_process_does_not_create_its_own_expense(
        self,
    ):
        invoice = make_document(self.world, invoice_fields())
        boleto = make_document(self.world, boleto_fields())
        confirmed_process(invoice, boleto)
        with pytest.raises(DraftInvalid) as raised:
            build_draft(boleto)
        assert codes(raised.value) == ["covered_by_invoice"]

    def test_a_pending_process_does_not_cover_the_boleto(self):
        invoice = make_document(self.world, invoice_fields())
        boleto = make_document(self.world, boleto_fields())
        process = PaymentProcess.objects.create(invoice=invoice)  # PENDING
        process.boletos.set([boleto])
        with pytest.raises(DraftInvalid) as raised:
            build_draft(boleto)
        assert codes(raised.value) == ["payment_process_missing"]


class InvoiceDraftTests(TestCase):
    def setUp(self):
        make_tenant("tenant-draft-invoice")
        self.world = make_world()

    def test_invoice_without_a_confirmed_process_waits_for_the_match(self):
        document = make_document(self.world, invoice_fields())
        with pytest.raises(DraftInvalid) as raised:
            build_draft(document)
        assert codes(raised.value) == ["payment_process_missing"]
        assert "processo de pagamento" in raised.value.errors[0].message

    def test_the_expense_of_a_confirmed_process_carries_the_erp_links(self):
        invoice = make_document(self.world, invoice_fields())
        confirmed_process(invoice, make_document(self.world, boleto_fields()))
        draft = build_draft(invoice)
        assert draft.kind == "invoice"
        assert draft.condominium_external_id == CONDOMINIUM_ERP_ID
        assert draft.chart_external_id == CHART_ERP_ID
        assert draft.account_code == "2.1.02"
        assert draft.supplier_tax_id == SUPPLIER_CNPJ
        assert draft.amount == Decimal("1000.00")
        assert [(i.amount, i.due_date) for i in draft.installments] == [
            (Decimal("1000.00"), date(2026, 7, 20))
        ]

    def test_the_pdfs_of_the_invoice_and_its_boletos_go_as_attachments(self):
        invoice = make_document(self.world, invoice_fields(), filename="nota.pdf")
        boleto = make_document(self.world, boleto_fields(), filename="boleto.pdf")
        confirmed_process(invoice, boleto)
        draft = build_draft(invoice)
        assert [(a.document_id, a.filename) for a in draft.attachments] == [
            (str(invoice.id), "nota.pdf"),
            (str(boleto.id), "boleto.pdf"),
        ]
        assert draft.attachments[0].file_uri == "s3://x/nota.pdf"
        assert draft.summary()["attachments"] == ["nota.pdf", "boleto.pdf"]

    def test_invoice_takes_installments_from_the_confirmed_process(self):
        invoice = make_document(self.world, invoice_fields(valor_nota="2000,00"))
        first = make_document(
            self.world,
            boleto_fields(valor_boleto="1000,00", data_vencimento="2026-08-10"),
        )
        second = make_document(
            self.world,
            boleto_fields(valor_boleto="1000,00", data_vencimento="2026-07-10"),
        )
        confirmed_process(invoice, first, second)
        draft = build_draft(invoice)
        assert draft.kind == "invoice"
        assert draft.document_number == "123"
        assert draft.issue_date == date(2026, 7, 1)
        # Ordenadas por vencimento.
        assert [i.due_date for i in draft.installments] == [
            date(2026, 7, 10),
            date(2026, 8, 10),
        ]
        assert draft.amount == Decimal("2000.00")

    def test_boletos_that_do_not_add_up_to_the_invoice_are_flagged(self):
        invoice = make_document(self.world, invoice_fields(valor_nota="2000,00"))
        only = make_document(self.world, boleto_fields(valor_boleto="1000,00"))
        confirmed_process(invoice, only)
        with pytest.raises(DraftInvalid) as raised:
            build_draft(invoice)
        assert codes(raised.value) == ["amounts_diverge"]
        assert "1000.00" in raised.value.errors[0].message
        assert "2000.00" in raised.value.errors[0].message

    def test_a_boleto_without_due_date_or_amount_is_named_in_the_error(self):
        invoice = make_document(self.world, invoice_fields())
        bad = make_document(
            self.world,
            boleto_fields(data_vencimento="", valor_boleto=""),
            filename="boleto-ruim.pdf",
        )
        confirmed_process(invoice, bad)
        with pytest.raises(DraftInvalid) as raised:
            build_draft(invoice)
        assert set(codes(raised.value)) == {"amount_missing", "due_date_missing"}
        assert all("boleto-ruim.pdf" in e.message for e in raised.value.errors)


class ValidationRuleTests(TestCase):
    def setUp(self):
        make_tenant("tenant-draft-rules")

    def draft_errors(self, world, fields=None, **kwargs):
        document = make_document(world, fields or boleto_fields(), **kwargs)
        with pytest.raises(DraftInvalid) as raised:
            build_draft(document)
        return raised.value

    def test_condominium_not_identified(self):
        world = make_world()
        document = make_document(world, boleto_fields())
        document.condominium = None
        document.save()
        with pytest.raises(DraftInvalid) as raised:
            build_draft(document)
        assert "condominium_missing" in codes(raised.value)

    def test_condominium_not_linked_to_the_erp(self):
        invalid = self.draft_errors(make_world(linked=False))
        assert "condominium_not_linked" in codes(invalid)
        assert "Edifício Exemplo" in invalid.errors[0].message

    def test_account_missing(self):
        invalid = self.draft_errors(make_world(), classified=False)
        assert codes(invalid) == ["account_missing", "payment_process_missing"]

    def test_account_outside_the_condominium_chart(self):
        from accounting.models import (
            ChartOfAccounts,
            DocumentClassification,
            LedgerAccount,
        )

        world = make_world()
        document = make_document(world, boleto_fields(), classified=False)
        other_chart = ChartOfAccounts.objects.create(
            name="Outro", external_id="88", external_source="superlogica"
        )
        stray = LedgerAccount.objects.create(chart=other_chart, code="9.9", name="Fora")
        DocumentClassification.objects.create(
            document=document,
            ledger_account=stray,
            origin=DocumentClassification.Origin.MANUAL,
        )
        with pytest.raises(DraftInvalid) as raised:
            build_draft(document)
        assert "account_outside_chart" in codes(raised.value)
        assert "9.9" in raised.value.errors[0].message

    def test_chart_not_linked_to_the_erp(self):
        world = make_world()
        world["chart"].external_id = ""
        world["chart"].save()
        invalid = self.draft_errors(world)
        assert "account_not_linked" in codes(invalid)

    def test_invalid_supplier_tax_id(self):
        invalid = self.draft_errors(
            make_world(), boleto_fields(cnpj_cpf_beneficiario="11111111111111")
        )
        assert codes(invalid) == ["supplier_tax_id_invalid", "payment_process_missing"]

    def test_missing_amount_and_due_date(self):
        invalid = self.draft_errors(
            make_world(), boleto_fields(valor_boleto="", data_vencimento="")
        )
        assert set(codes(invalid)) == {
            "amount_missing",
            "due_date_missing",
            "payment_process_missing",
        }

    def test_zero_amount_counts_as_missing(self):
        invalid = self.draft_errors(make_world(), boleto_fields(valor_boleto="0,00"))
        assert "amount_missing" in codes(invalid)

    def test_all_problems_are_reported_at_once(self):
        world = make_world(linked=False)
        invalid = self.draft_errors(
            world,
            boleto_fields(
                cnpj_cpf_beneficiario="", valor_boleto="", data_vencimento=""
            ),
            classified=False,
        )
        assert set(codes(invalid)) >= {
            "condominium_not_linked",
            "account_missing",
            "supplier_tax_id_invalid",
            "amount_missing",
            "due_date_missing",
        }

    def test_a_document_that_is_neither_invoice_nor_boleto_is_not_supported(self):
        invalid = self.draft_errors(make_world(), {"qualquer": "coisa"})
        assert codes(invalid) == ["document_not_supported"]

    def test_every_error_has_a_portuguese_message(self):
        invalid = self.draft_errors(
            make_world(linked=False), boleto_fields(valor_boleto=""), classified=False
        )
        for error in invalid.errors:
            assert error.message and error.message[0].isupper()


class FingerprintTests(TestCase):
    def setUp(self):
        make_tenant("tenant-draft-fp")
        self.world = make_world()

    def test_fingerprint_changes_when_what_goes_to_the_erp_changes(self):
        document = make_document(self.world, invoice_fields())
        boleto = make_document(self.world, boleto_fields())
        confirmed_process(document, boleto)
        before = build_draft(document).fingerprint()
        assert build_draft(document).fingerprint() == before

        for item, field in ((document, "valor_nota"), (boleto, "valor_boleto")):
            fields = item.extraction_result.fields
            fields[field] = {"value": "1001,00", "confidence": 1.0}
            item.extraction_result.fields = fields
            item.extraction_result.save()
        assert build_draft(document).fingerprint() != before


def only(invalid: DraftInvalid, code: str):
    found = [error for error in invalid.errors if error.code == code]
    assert len(found) == 1, codes(invalid)
    return found[0]


def raised_by(document) -> DraftInvalid:
    with pytest.raises(DraftInvalid) as raised:
        build_draft(document)
    return raised.value


class ErrorLocationTests(TestCase):
    """Cada erro diz o que corrigir, em qual campo e em qual documento."""

    def setUp(self):
        make_tenant("tenant-draft-location")
        self.world = make_world()

    def assert_location(self, error, *, fix, fields=(), document):
        assert error.fix == fix
        assert error.fields == tuple(fields)
        assert error.document_id == str(document.id)

    def test_condominium_missing_points_to_the_condominium(self):
        document = make_document(self.world, boleto_fields())
        document.condominium = None
        document.save()
        error = only(raised_by(document), "condominium_missing")
        self.assert_location(error, fix="condominium", document=document)

    def test_condominium_not_linked_points_to_the_registry_link(self):
        condominium = self.world["condominium"]
        condominium.external_source, condominium.external_id = "", ""
        condominium.save()
        document = make_document(self.world, boleto_fields())
        error = only(raised_by(document), "condominium_not_linked")
        self.assert_location(error, fix="erp_link", document=document)

    def test_account_not_linked_points_to_the_registry_link(self):
        self.world["chart"].external_id = ""
        self.world["chart"].save()
        document = make_document(self.world, boleto_fields())
        error = only(raised_by(document), "account_not_linked")
        self.assert_location(error, fix="erp_link", document=document)

    def test_account_missing_and_outside_chart_point_to_the_ledger_account(self):
        missing = make_document(self.world, boleto_fields(), classified=False)
        self.assert_location(
            only(raised_by(missing), "account_missing"),
            fix="ledger_account",
            document=missing,
        )
        other_chart = ChartOfAccounts.objects.create(name="Outro", external_id="88")
        other = LedgerAccount.objects.create(chart=other_chart, code="9.9", name="X")
        outside = make_document(self.world, boleto_fields())
        outside.classification.ledger_account = other
        outside.classification.save()
        self.assert_location(
            only(raised_by(outside), "account_outside_chart"),
            fix="ledger_account",
            document=outside,
        )

    def test_invalid_supplier_tax_id_names_the_fields_of_each_kind(self):
        invoice = make_document(self.world, invoice_fields(cnpj_fornecedor="111"))
        confirmed_process(invoice, make_document(self.world, boleto_fields()))
        self.assert_location(
            only(raised_by(invoice), "supplier_tax_id_invalid"),
            fix="fields",
            fields=("cnpj_fornecedor", "cpf_fornecedor"),
            document=invoice,
        )
        boleto = make_document(self.world, boleto_fields(cnpj_cpf_beneficiario=""))
        self.assert_location(
            only(raised_by(boleto), "supplier_tax_id_invalid"),
            fix="fields",
            fields=("cnpj_cpf_beneficiario",),
            document=boleto,
        )

    def test_a_valid_cpf_in_the_second_invoice_field_is_accepted(self):
        invoice = make_document(
            self.world,
            invoice_fields(cnpj_fornecedor="", cpf_fornecedor="52998224725"),
        )
        confirmed_process(invoice, make_document(self.world, boleto_fields()))
        assert build_draft(invoice).supplier_tax_id == "52998224725"

    def test_amount_missing_names_the_amount_fields_of_each_kind(self):
        invoice = make_document(self.world, invoice_fields(valor_nota=""))
        confirmed_process(invoice, make_document(self.world, boleto_fields()))
        self.assert_location(
            only(raised_by(invoice), "amount_missing"),
            fix="fields",
            fields=("valor_nota",),
            document=invoice,
        )
        boleto = make_document(self.world, boleto_fields(valor_boleto=""))
        self.assert_location(
            only(raised_by(boleto), "amount_missing"),
            fix="fields",
            fields=("valor_boleto", "valor_documento"),
            document=boleto,
        )

    def test_errors_of_a_linked_boleto_point_to_the_boleto_not_the_invoice(self):
        invoice = make_document(self.world, invoice_fields())
        boleto = make_document(
            self.world, boleto_fields(valor_boleto="", data_vencimento="")
        )
        confirmed_process(invoice, boleto)
        invalid = raised_by(invoice)
        self.assert_location(
            only(invalid, "amount_missing"),
            fix="fields",
            fields=("valor_boleto", "valor_documento"),
            document=boleto,
        )
        self.assert_location(
            only(invalid, "due_date_missing"),
            fix="fields",
            fields=("data_vencimento",),
            document=boleto,
        )

    def test_due_date_missing_on_a_boleto_names_the_due_date(self):
        boleto = make_document(self.world, boleto_fields(data_vencimento=""))
        self.assert_location(
            only(raised_by(boleto), "due_date_missing"),
            fix="fields",
            fields=("data_vencimento",),
            document=boleto,
        )

    def test_invoice_without_process_asks_for_the_payment_process(self):
        invoice = make_document(self.world, invoice_fields())
        self.assert_location(
            only(raised_by(invoice), "payment_process_missing"),
            fix="payment_process",
            document=invoice,
        )

    def test_diverging_amounts_point_to_the_invoice_amount_and_the_boletos(self):
        invoice = make_document(self.world, invoice_fields())
        first = make_document(self.world, boleto_fields(valor_boleto="300,00"))
        second = make_document(self.world, boleto_fields(valor_boleto="300,00"))
        confirmed_process(invoice, first, second)
        error = only(raised_by(invoice), "amounts_diverge")
        self.assert_location(
            error, fix="fields", fields=("valor_nota",), document=invoice
        )
        assert set(error.related_document_ids) == {str(first.id), str(second.id)}

    def test_unsupported_and_covered_documents_have_nothing_to_fix(self):
        other = make_document(self.world, {"nome": "contrato"})
        self.assert_location(
            only(raised_by(other), "document_not_supported"),
            fix="none",
            document=other,
        )
        invoice = make_document(self.world, invoice_fields())
        boleto = make_document(self.world, boleto_fields())
        confirmed_process(invoice, boleto)
        self.assert_location(
            only(raised_by(boleto), "covered_by_invoice"), fix="none", document=boleto
        )

    def test_location_is_part_of_the_serialized_error(self):
        boleto = make_document(self.world, boleto_fields(data_vencimento=""))
        error = only(raised_by(boleto), "due_date_missing")
        assert error.as_dict()["fields"] == ["data_vencimento"]
        assert error.location() == {
            "code": "due_date_missing",
            "message": "O boleto está sem data de vencimento.",
            "fix": "fields",
            "fields": ["data_vencimento"],
            "document_id": str(boleto.id),
            "related_document_ids": [],
        }
