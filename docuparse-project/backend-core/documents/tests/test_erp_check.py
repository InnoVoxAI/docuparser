"""Conferência local contra a despesa do Superlógica (GET /documents/:id/erp/check).

A conferência só lê: não exige aprovação, não grava nada, não cria tentativa de envio
e não chama o ERP (os tokens dos tenants abrem uma licença de produção). Também
cobre a trava de correção: aprovado e ainda não enviado continua corrigível.
"""

from __future__ import annotations

from unittest.mock import patch

from accounting.models import LedgerAccount
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from erp_export.tests.helpers import boleto_fields, invoice_fields, make_document

from documents.models import Document, DocumentEvent, ERPIntegrationAttempt
from documents.services.erp_flow import corrections_allowed
from documents.tests.test_erp_flow import ErpFlowTestCase

Status = ERPIntegrationAttempt.Status
_READ_ONLY_PREFIXES = ("SELECT", "SAVEPOINT", "RELEASE SAVEPOINT", "SET ")


def _fail(*args, **kwargs):  # noqa: ANN002, ANN003
    raise AssertionError("A conferência não pode chamar o ERP nem publicar envio.")


class ErpCheckTestCase(ErpFlowTestCase):
    def check(self, document=None):
        response = self.client.get(
            reverse("document-erp-check", args=[(document or self.document).id])
        )
        assert response.status_code == 200, response.content
        return response.json()

    def attempt_for(self, status, *, retryable=False, document=None):
        return ERPIntegrationAttempt.objects.create(
            document=document or self.document,
            idempotency_key=f"k-{(document or self.document).id}-{status}-{retryable}",
            status=status,
            response_payload={"retryable": retryable},
        )

    def set_status(self, status, document=None):
        document = document or self.document
        Document.objects.filter(pk=document.pk).update(status=status)
        document.refresh_from_db()
        return document


class CheckEndpointTests(ErpCheckTestCase):
    def test_a_compliant_payment_process_passes_with_the_summary(self):
        body = self.check()
        assert body["status"] == "compliant"
        assert body["kind"] == "invoice"
        assert body["errors"] == []
        assert body["summary"]["amount"] == "1000.00"
        assert body["can_correct"] is True

    def test_a_correct_document_without_a_confirmed_match_awaits_payment(self):
        for fields in (boleto_fields(numero_documento="B-7"), invoice_fields()):
            with self.subTest(fields=sorted(fields)):
                document = make_document(self.world, fields)
                body = self.check(document)
                assert body["status"] == "awaiting_payment"
                assert [e["code"] for e in body["errors"]] == [
                    "payment_process_missing"
                ]
                assert body["errors"][0]["fix"] == "payment_process"

    def test_it_does_not_need_approval(self):
        self.set_status(Document.Status.VALIDATION_PENDING)
        assert self.check()["status"] == "compliant"

    def test_every_problem_comes_with_where_to_fix_it(self):
        document = make_document(
            self.world,
            boleto_fields(cnpj_cpf_beneficiario="", data_vencimento=""),
            classified=False,
        )
        body = self.check(document)
        assert body["status"] == "non_compliant"
        by_code = {error["code"]: error for error in body["errors"]}
        assert set(by_code) == {
            "account_missing",
            "supplier_tax_id_invalid",
            "due_date_missing",
            "payment_process_missing",
        }
        assert by_code["account_missing"]["fix"] == "ledger_account"
        assert by_code["supplier_tax_id_invalid"]["fields"] == ["cnpj_cpf_beneficiario"]
        assert by_code["due_date_missing"]["fields"] == ["data_vencimento"]
        assert {e["document_id"] for e in body["errors"]} == {str(document.id)}

    def test_documents_without_their_own_expense_are_not_applicable(self):
        other = make_document(self.world, {"nome": "contrato"})
        body = self.check(other)
        assert body["status"] == "not_applicable"
        assert [e["code"] for e in body["errors"]] == ["document_not_supported"]

    def test_it_writes_nothing_and_calls_nothing(self):
        document = make_document(
            self.world, invoice_fields(valor_nota=""), classified=False
        )
        events_before = DocumentEvent.objects.count()
        updated_before = document.updated_at
        with (
            patch("erp_export.connector.SuperlogicaClient", _fail),
            patch("erp_export.connector.SuperlogicaWriter", _fail),
            patch(
                "documents.services.erp_publisher.publish_erp_integration_requested",
                _fail,
            ),
            patch("documents.services.erp_publisher._enqueue_erp_dispatch", _fail),
            CaptureQueriesContext(connection) as queries,
        ):
            self.check(document)
            self.check()
        writes = [
            q["sql"]
            for q in queries.captured_queries
            if not q["sql"].lstrip().upper().startswith(_READ_ONLY_PREFIXES)
        ]
        assert writes == []
        assert ERPIntegrationAttempt.objects.count() == 0
        assert DocumentEvent.objects.count() == events_before
        document.refresh_from_db()
        assert document.updated_at == updated_before

    def test_the_result_updates_after_the_fields_are_corrected(self):
        document = make_document(self.world, boleto_fields(data_vencimento=""))
        assert self.check(document)["status"] == "non_compliant"
        fields = [
            {"name": name, "value": value}
            for name, value in boleto_fields(data_vencimento="2026-08-10").items()
        ]
        response = self.client.put(
            reverse("document-save-fields", args=[document.id]),
            {"fields": fields, "base_version_number": None},
            format="json",
        )
        assert response.status_code == 201, response.content
        # Os dados conferem; só falta o match de pagamento confirmado.
        assert self.check(document)["status"] == "awaiting_payment"

    def test_the_erp_status_errors_carry_the_location_too(self):
        # O erro da despesa da nota está no boleto do processo: aponta para ele.
        fields = self.boleto.extraction_result.fields
        fields["data_vencimento"] = {"value": "", "confidence": 1.0}
        self.boleto.extraction_result.fields = fields
        self.boleto.extraction_result.save()
        self.use_mode()
        ERPIntegrationAttempt.objects.create(
            document=self.document,
            idempotency_key="k-pending",
            status=Status.PENDING_CONFIRMATION,
        )
        body = self.client.get(reverse("document-erp", args=[self.document.id])).json()
        assert body["state"] == "blocked"
        assert body["errors"][0]["fields"] == ["data_vencimento"]
        assert body["errors"][0]["document_id"] == str(self.boleto.id)


class CorrectionLockTests(ErpCheckTestCase):
    def test_corrections_follow_what_was_sent_to_the_erp(self):
        cases = [
            (Document.Status.VALIDATION_PENDING, None, False, True),
            (Document.Status.APPROVED, None, False, True),
            (Document.Status.APPROVED, Status.PENDING_CONFIRMATION, False, True),
            (Document.Status.ERP_INTEGRATION_REQUESTED, Status.DRY_RUN, False, True),
            (Document.Status.ERP_FAILED, Status.FAILED, False, True),
            (Document.Status.ERP_FAILED, Status.FAILED, True, False),
            (Document.Status.ERP_INTEGRATION_REQUESTED, Status.REQUESTED, False, False),
            (Document.Status.ERP_INTEGRATION_REQUESTED, None, False, False),
            (Document.Status.ERP_SENT, Status.SENT, False, False),
            (Document.Status.REJECTED, None, False, False),
        ]
        for doc_status, attempt_status, retryable, expected in cases:
            with self.subTest(doc_status=doc_status, attempt=attempt_status):
                document = make_document(self.world, boleto_fields())
                self.set_status(doc_status, document)
                if attempt_status:
                    self.attempt_for(
                        attempt_status, retryable=retryable, document=document
                    )
                assert corrections_allowed(document) is expected

    def test_approved_and_not_sent_accepts_condominium_account_and_fields(self):
        account = LedgerAccount.objects.create(
            chart=self.world["chart"], code="2.1.03", name="Limpeza"
        )
        self.set_status(Document.Status.APPROVED)
        self.attempt_for(Status.PENDING_CONFIRMATION)
        assert self.put_account(account).status_code == 200
        assert self.put_condominium().status_code == 200
        assert self.put_fields().status_code == 201

    def test_sent_or_rejected_refuses_every_correction(self):
        account = LedgerAccount.objects.create(
            chart=self.world["chart"], code="2.1.03", name="Limpeza"
        )
        for status, attempt in (
            (Document.Status.ERP_SENT, Status.SENT),
            (Document.Status.REJECTED, None),
        ):
            with self.subTest(status=status):
                ERPIntegrationAttempt.objects.all().delete()
                self.set_status(status)
                if attempt:
                    self.attempt_for(attempt)
                for response in (
                    self.put_account(account),
                    self.put_condominium(),
                    self.put_fields(),
                ):
                    assert response.status_code == 409
                    assert response.json()["code"] == "document_locked"
                assert self.check()["can_correct"] is False

    def put_account(self, account):
        return self.client.put(
            reverse("document-ledger-account", args=[self.document.id]),
            {"ledger_account_id": str(account.id)},
            format="json",
        )

    def put_condominium(self):
        return self.client.put(
            reverse("document-condominium", args=[self.document.id]),
            {"condominium_id": str(self.world["condominium"].id)},
            format="json",
        )

    def put_fields(self):
        fields = [
            {"name": name, "value": value}
            for name, value in boleto_fields(valor_boleto="1100,00").items()
        ]
        return self.client.put(
            reverse("document-save-fields", args=[self.document.id]),
            {"fields": fields, "base_version_number": None},
            format="json",
        )


class PipelineClassificationStepTests(ErpCheckTestCase):
    def step(self, document):
        steps = self.client.get(reverse("document-pipeline", args=[document.id])).json()
        return {s["key"]: s for s in steps["steps"]}["classification"]

    def test_before_approval_the_step_waits_and_runs_no_check(self):
        self.set_status(Document.Status.VALIDATION_PENDING)
        step = self.step(self.document)
        assert step["status"] == "PENDING"
        assert step["check"] is None

    def test_after_approval_the_step_shows_the_check(self):
        compliant = self.step(self.document)
        assert compliant["status"] == "OK"
        assert compliant["check"]["status"] == "compliant"

        broken = make_document(self.world, boleto_fields(valor_boleto=""))
        step = self.step(broken)
        assert step["status"] == "ERROR"
        assert [e["code"] for e in step["check"]["errors"]] == [
            "amount_missing",
            "payment_process_missing",
        ]

        waiting = make_document(self.world, invoice_fields(numero_nota="77"))
        step = self.step(waiting)
        assert step["status"] == "PENDING"
        assert step["check"]["status"] == "awaiting_payment"

        other = make_document(self.world, {"nome": "contrato"})
        assert self.step(other)["status"] == "SKIPPED"

    def test_an_erp_failure_stays_an_error_even_when_the_check_passes(self):
        self.set_status(Document.Status.ERP_FAILED)
        step = self.step(self.document)
        assert step["status"] == "ERROR"
        assert step["check"]["status"] == "compliant"
