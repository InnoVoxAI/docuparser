"""Aprovação automática de documentos e de processos de pagamento."""

from __future__ import annotations

import json
from contextlib import ExitStack
from unittest.mock import MagicMock, patch
from uuid import uuid4

from catalog.models import SchemaConfig
from condominiums.tests.base import TenantAPITestCase
from django.urls import reverse

from documents.models import (
    SETTINGS_SINGLETON_ID,
    ApprovalSettings,
    Document,
    ExtractionResult,
    PaymentProcess,
    ValidationDecision,
)
from documents.services.auto_approval import (
    AUTO_APPROVAL_USERNAME,
    auto_approve_document,
    auto_confirm_payments,
)
from documents.services.ocr_processor import auto_extract_after_ocr
from documents.services.payment_processes import suggest_boletos

SUPPLIER = "09.769.035/0001-64"
PREPARE = "documents.services.erp_flow.prepare_after_approval"


class AutoApprovalTestCase(TenantAPITestCase):
    def enable(self, *, documents: bool = False, payments: bool = False) -> None:
        ApprovalSettings.objects.update_or_create(
            id=SETTINGS_SINGLETON_ID,
            defaults={
                "auto_approve_documents": documents,
                "auto_approve_payments": payments,
            },
        )

    def doc(
        self,
        confidence: float = 0.95,
        status: str = Document.Status.VALIDATION_PENDING,
        fields: dict | None = None,
    ) -> Document:
        document = Document.objects.create(
            status=status,
            channel="manual",
            file_uri=f"local://documents/{uuid4()}/original",
            raw_text_uri=f"local://documents/{uuid4()}/raw_text.json",
        )
        ExtractionResult.objects.create(
            document=document,
            schema_id="x",
            schema_version="v1",
            fields=fields or {"campo": "valor"},
            confidence=confidence,
        )
        return document


class ApprovalSettingsApiTests(AutoApprovalTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.url = reverse("approval-settings")

    def test_defaults_are_off_and_expose_the_threshold(self) -> None:
        self.authenticate("operator")
        body = self.client.get(self.url).json()

        assert body["auto_approve_documents"] is False
        assert body["auto_approve_payments"] is False
        assert body["min_confidence"] == 0.9

    def test_reviewer_turns_it_on(self) -> None:
        self.authenticate("reviewer")
        response = self.client.patch(
            self.url, {"auto_approve_documents": True}, format="json"
        )

        assert response.status_code == 200
        assert response.json()["auto_approve_documents"] is True
        assert response.json()["auto_approve_payments"] is False
        config = ApprovalSettings.objects.get(id=SETTINGS_SINGLETON_ID)
        assert config.auto_approve_documents is True

    def test_who_cannot_validate_cannot_change_it(self) -> None:
        self.authenticate("operator")
        response = self.client.patch(
            self.url, {"auto_approve_payments": True}, format="json"
        )

        assert response.status_code == 403
        assert not ApprovalSettings.objects.filter(auto_approve_payments=True).exists()


@patch(PREPARE)
class AutoApproveDocumentTests(AutoApprovalTestCase):
    def test_off_by_default(self, prepare) -> None:
        document = self.doc(0.99)

        assert auto_approve_document(document) is False
        document.refresh_from_db()
        assert document.status == Document.Status.VALIDATION_PENDING
        prepare.assert_not_called()

    def test_approves_at_or_above_the_threshold(self, prepare) -> None:
        self.enable(documents=True)
        document = self.doc(0.9)

        assert auto_approve_document(document) is True
        document.refresh_from_db()
        assert document.status == Document.Status.APPROVED
        decision = ValidationDecision.objects.get(document=document)
        assert decision.decision == ValidationDecision.Decision.APPROVED
        assert decision.decided_by.username == AUTO_APPROVAL_USERNAME
        assert decision.decided_by.is_active is False
        assert "90%" in decision.notes
        prepare.assert_called_once()

    def test_below_the_threshold_waits_for_the_operator(self, prepare) -> None:
        self.enable(documents=True)
        document = self.doc(0.89)

        assert auto_approve_document(document) is False
        document.refresh_from_db()
        assert document.status == Document.Status.VALIDATION_PENDING
        assert not ValidationDecision.objects.exists()

    def test_never_overrides_an_operator_decision(self, prepare) -> None:
        self.enable(documents=True)
        document = self.doc(0.99, status=Document.Status.REJECTED)

        assert auto_approve_document(document) is False
        document.refresh_from_db()
        assert document.status == Document.Status.REJECTED
        prepare.assert_not_called()


class PipelineAutoApprovalTests(AutoApprovalTestCase):
    def _extract(self, document: Document, confidence: float) -> None:
        storage = MagicMock()
        storage.get_bytes.return_value = json.dumps({"raw_text": "texto"}).encode()
        schema = SchemaConfig.objects.create(
            schema_id=f"s-{uuid4()}", version="v1", definition={"fields": []}
        )
        with ExitStack() as stack:
            stack.enter_context(
                patch(
                    "documents.services.ocr_processor.get_storage",
                    return_value=storage,
                )
            )
            stack.enter_context(
                patch(
                    "documents.services.ocr_processor._resolve_schema_for_extraction",
                    return_value=schema,
                )
            )
            stack.enter_context(
                patch("documents.services.ocr_processor.run_classification_safely")
            )
            client = stack.enter_context(
                patch("documents.services.ocr_processor.LangExtractClient")
            )
            client.return_value.extract_with_schema.return_value = {
                "fields": {"campo": "valor"},
                "confidence": confidence,
            }
            stack.enter_context(patch(PREPARE))
            auto_extract_after_ocr(document)

    def test_extraction_with_high_confidence_is_approved(self) -> None:
        self.enable(documents=True)
        document = self.doc(0.0, status=Document.Status.OCR_COMPLETED)

        self._extract(document, 0.95)

        document.refresh_from_db()
        assert document.status == Document.Status.APPROVED

    def test_extraction_with_low_confidence_goes_to_validation(self) -> None:
        self.enable(documents=True)
        document = self.doc(0.0, status=Document.Status.OCR_COMPLETED)

        self._extract(document, 0.6)

        document.refresh_from_db()
        assert document.status == Document.Status.VALIDATION_PENDING


class AutoConfirmPaymentsTests(AutoApprovalTestCase):
    approved = Document.Status.APPROVED

    def invoice(self, confidence: float = 0.95, status: str = approved) -> Document:
        return self.doc(
            confidence,
            status,
            {"cnpj_fornecedor": SUPPLIER, "valor_nota": "1000.00"},
        )

    def boleto(self, confidence: float = 0.95, status: str = approved) -> Document:
        return self.doc(
            confidence,
            status,
            {"cnpj_cpf_beneficiario": SUPPLIER, "valor_boleto": "1000.00"},
        )

    def test_off_by_default(self) -> None:
        invoice, boleto = self.invoice(), self.boleto()
        process = suggest_boletos(invoice.id, [boleto.id])

        assert auto_confirm_payments(boleto) == []
        process.refresh_from_db()
        assert process.status == PaymentProcess.Status.PENDING

    def test_confirms_when_every_document_is_approved_and_confident(self) -> None:
        self.enable(payments=True)
        invoice, boleto = self.invoice(), self.boleto()
        process = suggest_boletos(invoice.id, [boleto.id])

        confirmed = auto_confirm_payments(boleto)

        assert [p.id for p in confirmed] == [process.id]
        process.refresh_from_db()
        assert process.status == PaymentProcess.Status.CONFIRMED
        assert process.decided_by.username == AUTO_APPROVAL_USERNAME

    def test_waits_while_a_document_is_not_approved(self) -> None:
        self.enable(payments=True)
        invoice = self.invoice()
        boleto = self.boleto(status=Document.Status.VALIDATION_PENDING)
        process = suggest_boletos(invoice.id, [boleto.id])

        assert auto_confirm_payments(invoice) == []
        process.refresh_from_db()
        assert process.status == PaymentProcess.Status.PENDING

    def test_waits_when_a_document_has_low_confidence(self) -> None:
        self.enable(payments=True)
        invoice, boleto = self.invoice(), self.boleto(confidence=0.8)
        process = suggest_boletos(invoice.id, [boleto.id])

        assert auto_confirm_payments(invoice) == []
        process.refresh_from_db()
        assert process.status == PaymentProcess.Status.PENDING

    def test_manual_grouping_always_waits_for_the_operator(self) -> None:
        self.enable(payments=True)
        invoice, boleto = self.invoice(), self.boleto()
        process = suggest_boletos(invoice.id, [boleto.id])
        process.origin = PaymentProcess.Origin.MANUAL
        process.save()

        assert auto_confirm_payments(invoice) == []
        process.refresh_from_db()
        assert process.status == PaymentProcess.Status.PENDING

    def test_manual_approval_of_the_last_document_confirms_the_process(self) -> None:
        self.enable(payments=True)
        self.authenticate("reviewer")
        invoice = self.invoice()
        boleto = self.boleto(status=Document.Status.VALIDATION_PENDING)
        process = suggest_boletos(invoice.id, [boleto.id])

        response = self.client.post(
            reverse("document-validate", args=[boleto.id]),
            {"decision": "approved"},
            format="json",
        )

        assert response.status_code == 201
        process.refresh_from_db()
        assert process.status == PaymentProcess.Status.CONFIRMED
