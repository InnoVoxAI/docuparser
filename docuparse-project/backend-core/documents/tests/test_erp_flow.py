"""Lançamento da despesa no ERP pelo processo de pagamento: aprovar os documentos,
confirmar o match (que envia), falhar, corrigir e reenviar.

Nenhum teste fala com o Superlógica: o conftest de `erp_export/tests` bloqueia HTTP
real, e as chamadas passam por sessões falsas.
"""

from __future__ import annotations

import os
import tempfile
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

import pytest
import requests
from condominiums.tests.base import TenantAPITestCase
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.urls import reverse
from django.utils import timezone
from erp_export import payload
from erp_export.policy import LIVE_WRITES_ENV, SANDBOX_HOSTS_ENV
from erp_export.tests.conftest import block_real_http  # noqa: F401 (fixture autouse)
from erp_export.tests.helpers import (
    SANDBOX_HOST,
    SANDBOX_URL,
    SUPPLIER_CNPJ,
    FakeResponse,
    FakeSession,
    FakeStorage,
    boleto_fields,
    confirm_payment,
    invoice_fields,
    make_document,
    make_settings,
    make_world,
    save_fake_tokens,
)
from erp_export.tests.test_lookup import expense, reader
from erp_export.writer import SuperlogicaWriter
from events import validate_event
from jobqueue.models import ProcessingJob
from jobqueue.worker import Worker
from rest_framework_simplejwt.tokens import RefreshToken
from tenants.models import UserProfile
from users.models import Permission, Role

from documents.models import (
    Document,
    DocumentEvent,
    ERPIntegrationAttempt,
    IntegrationSettings,
    PaymentProcess,
    ValidationDecision,
)
from documents.services import erp_retry
from documents.services.erp_flow import prepare_after_approval, send_process_if_ready
from documents.services.erp_retry import FINGERPRINT_KEY, STARTED_KEY
from documents.services.event_consumers import consume_erp_integration_requested

Mode = IntegrationSettings.SuperlogicaMode
Status = ERPIntegrationAttempt.Status
SUPPLIER_ROW = {
    payload.SUPPLIER_ID_KEY: "321",
    payload.SUPPLIER_TAX_ID_KEYS[0]: SUPPLIER_CNPJ,
}

SENDER_PERMISSIONS = ["inbox.view", "documents.validate", "erp.send"]


class ErpFlowTestCase(TenantAPITestCase):
    def setUp(self) -> None:
        super().setUp()
        for code in SENDER_PERMISSIONS:
            Permission.objects.get_or_create(code=code, defaults={"description": code})
        self.tokens["sender"] = self._token("sender", SENDER_PERMISSIONS)
        self.authenticate("sender")

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(
            os.environ,
            {SANDBOX_HOSTS_ENV: SANDBOX_HOST, "DOCUPARSE_LOCAL_EVENT_DIR": tmp.name},
        )
        env.start()
        self.addCleanup(env.stop)
        events = self.settings(DOCUPARSE_LOCAL_EVENT_DIR=tmp.name)
        events.enable()
        self.addCleanup(events.disable)
        os.environ.pop(LIVE_WRITES_ENV, None)

        self.world = make_world()
        # A despesa é do processo: a nota (self.document) a lança com o boleto.
        self.document = make_document(self.world, invoice_fields(), filename="nota.pdf")
        self.boleto = make_document(self.world, boleto_fields(), filename="boleto.pdf")
        self.process = confirm_payment(self.document, self.boleto)
        self.read_session = FakeSession(
            {("GET", "fornecedores"): [SUPPLIER_ROW], ("GET", "despesas"): []}
        )
        files = iter(range(1, 100))
        self.write_session = FakeSession(
            {
                ("POST", "despesas"): [{"id_despesa_des": "9001"}],
                ("POST", "arquivos"): lambda **kw: FakeResponse(
                    200,
                    [{"status": "200", "data": {"id_arquivo_arq": f"f{next(files)}"}}],
                ),
                ("POST", "anexar"): [{"status": "200", "msg": "Sucesso."}],
            }
        )
        storage = patch("erp_export.connector.get_storage", return_value=FakeStorage())
        storage.start()
        self.addCleanup(storage.stop)
        self.dispatched: list[dict] = []

    # --- infraestrutura -------------------------------------------------

    def _token(self, role_name: str, permissions: list[str]) -> str:
        role, _ = Role.objects.get_or_create(name=role_name)
        role.permissions.set(Permission.objects.filter(code__in=permissions))
        user = self.user_model.objects.create_user(
            username=f"{role_name}@erp.test", password="pw"
        )
        UserProfile.objects.create(user=user, tenant=self.tenant, role_ref=role)
        token = RefreshToken.for_user(user)
        token["tenant"] = self.tenant.slug
        return str(token.access_token)

    @property
    def user_model(self):
        from django.contrib.auth import get_user_model

        return get_user_model()

    def use_mode(self, mode=Mode.SANDBOX, *, dry_run=False, base_url=SANDBOX_URL):
        config = make_settings(mode, dry_run=dry_run, base_url=base_url)
        save_fake_tokens(config)
        return config

    def run_inline(self, *, inline_dispatch: bool = True):
        """Faz o envio, que iria para a fila (`erp_dispatch`), rodar na hora, com
        sessões falsas no lugar do ERP. O caminho pela fila e pelo worker está em
        `QueueModeTests`."""

        def inline(document, event):
            self.dispatched.append(event)
            consume_erp_integration_requested(event)

        patches = [
            patch(
                "erp_export.connector.SuperlogicaClient",
                lambda app, acc, url: reader(self.read_session),
            ),
            patch(
                "erp_export.connector.SuperlogicaWriter",
                lambda app, acc, url: SuperlogicaWriter(
                    app, acc, url, session=self.write_session
                ),
            ),
        ]
        if inline_dispatch:
            patches.append(
                patch(
                    "documents.services.erp_publisher._enqueue_erp_dispatch",
                    side_effect=inline,
                )
            )
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def send(self) -> bool:
        """O que confirmar o match (ou a última aprovação) faz: envia a despesa."""
        return send_process_if_ready(self.process)

    def expense_posts(self) -> list[dict]:
        return [c for c in self.write_session.posts() if c["path"] == "despesas"]

    def set_field(self, document, name, value):
        fields = document.extraction_result.fields
        fields[name] = {"value": value, "confidence": 1.0}
        document.extraction_result.fields = fields
        document.extraction_result.save()

    def confirm(self, document=None):
        return self.client.post(
            reverse("document-erp-confirm", args=[(document or self.document).id])
        )

    def retry(self, document=None):
        return self.client.post(
            reverse("document-erp-retry", args=[(document or self.document).id])
        )

    def erp(self, document=None):
        return self.client.get(
            reverse("document-erp", args=[(document or self.document).id])
        ).json()

    def attempt(self) -> ERPIntegrationAttempt:
        return ERPIntegrationAttempt.objects.get(document=self.document)

    def reload(self) -> Document:
        return Document.objects.get(pk=self.document.pk)

    def events(self, event_type):
        return DocumentEvent.objects.filter(
            document=self.document, event_type=event_type
        )


class SendTriggerTests(ErpFlowTestCase):
    """Nada vai ao ERP documento a documento: só o processo de pagamento confirmado,
    com a nota e todos os boletos aprovados."""

    def lone(self, fields):
        return make_document(self.world, fields, filename="avulso.pdf")

    def test_approving_a_lone_boleto_sends_nothing(self):
        self.use_mode()
        self.run_inline()
        boleto = self.lone(boleto_fields(numero_documento="B-9"))
        prepare_after_approval(boleto)
        assert not ERPIntegrationAttempt.objects.filter(document=boleto).exists()
        assert self.dispatched == []
        body = self.erp(boleto)
        assert body["state"] == "awaiting_payment"
        assert body["can_confirm"] is False
        response = self.confirm(boleto)
        assert response.status_code == 409
        assert response.json()["code"] == "payment_process_missing"

    def test_an_invoice_without_a_match_waits_for_it(self):
        self.use_mode()
        self.run_inline()
        invoice = self.lone(invoice_fields(numero_nota="999"))
        prepare_after_approval(invoice)
        assert self.dispatched == []
        assert self.erp(invoice)["state"] == "awaiting_payment"

    def test_approving_the_last_document_of_a_confirmed_process_sends_it(self):
        self.use_mode()
        self.run_inline()
        Document.objects.filter(pk=self.boleto.pk).update(
            status=Document.Status.VALIDATION_PENDING
        )
        prepare_after_approval(self.document)  # a nota sozinha não basta
        assert self.dispatched == []
        assert self.erp()["state"] == "awaiting_payment"

        response = self.client.post(
            reverse("document-validate", args=[self.boleto.id]),
            {"decision": ValidationDecision.Decision.APPROVED},
            format="json",
        )
        assert response.status_code == 201, response.content
        assert self.reload().status == Document.Status.ERP_SENT
        assert len(self.expense_posts()) == 1

    def test_confirming_the_match_sends_the_expense_with_both_pdfs(self):
        self.use_mode()
        self.run_inline()
        self.process.status = PaymentProcess.Status.PENDING
        self.process.save()
        response = self.client.post(
            reverse("payment-process-confirm", args=[self.process.id])
        )
        assert response.status_code == 200, response.content
        assert self.reload().status == Document.Status.ERP_SENT
        attempt = self.attempt()
        assert attempt.external_id == "9001"
        assert attempt.response_payload["attachments"]["status"] == "ok"
        paths = [c["path"] for c in self.write_session.posts()]
        assert paths == ["despesas", "arquivos", "arquivos", "anexar"]

    def test_confirming_the_match_before_the_approvals_sends_nothing_yet(self):
        self.use_mode()
        self.run_inline()
        Document.objects.filter(pk=self.boleto.pk).update(
            status=Document.Status.VALIDATION_PENDING
        )
        assert self.send() is False
        assert self.dispatched == []

    def test_the_boleto_shows_the_expense_of_its_invoice_without_actions(self):
        self.use_mode()
        self.run_inline()
        self.send()
        body = self.erp(self.boleto)
        assert body["state"] == "sent"
        assert body["invoice_id"] == str(self.document.id)
        assert body["can_confirm"] is False and body["can_retry"] is False
        response = self.confirm(self.boleto)
        assert response.status_code == 409
        assert response.json()["code"] == "covered_by_invoice"
        rows = self.client.get(reverse("processes-dashboard")).json()["results"]
        states = {row["id"]: row["erp_state"] for row in rows}
        assert states[str(self.boleto.id)] == "sent"

    def test_a_pending_expense_with_problems_waits_for_the_correction(self):
        self.use_mode()
        self.run_inline()
        self.document.condominium = None
        self.document.save()
        assert self.send() is False
        assert self.dispatched == []
        body = self.erp()
        assert body["state"] == "blocked"
        assert body["errors"][0]["code"] == "condominium_missing"

        self.document.condominium = self.world["condominium"]
        self.document.save()
        assert self.erp()["can_confirm"] is True
        assert self.confirm().status_code == 202
        assert self.reload().status == Document.Status.ERP_SENT

    def test_disabled_requests_but_never_dispatches(self):
        make_settings(Mode.DISABLED)
        self.run_inline()
        self.send()
        assert self.attempt().status == Status.REQUESTED
        assert self.reload().status == Document.Status.ERP_INTEGRATION_REQUESTED
        assert self.dispatched == []

    def test_mock_reaches_erp_sent_without_the_network(self):
        make_settings(Mode.MOCK)
        self.run_inline()
        self.send()
        assert self.reload().status == Document.Status.ERP_SENT
        assert self.attempt().external_id.startswith("mock-")
        assert self.write_session.calls == [] and self.read_session.calls == []

    def test_a_sent_invoice_does_not_take_new_boletos(self):
        self.use_mode()
        self.run_inline()
        self.send()
        late = make_document(self.world, boleto_fields(numero_documento="B-2"))
        pending = PaymentProcess.objects.create(invoice=self.document)
        pending.boletos.set([late])
        response = self.client.post(
            reverse("payment-process-confirm", args=[pending.id])
        )
        assert response.status_code == 409, response.content
        assert response.json()["code"] == "invoice_already_sent"
        assert len(self.expense_posts()) == 1

    def test_pagamentos_shows_where_the_expense_of_each_process_is(self):
        self.use_mode()
        self.run_inline()
        url = reverse("payment-process-detail", args=[self.process.id])
        assert self.client.get(url).json()["erp_state"] == "none"
        self.send()
        assert self.client.get(url).json()["erp_state"] == "sent"

    def test_a_boleto_sent_alone_before_this_flow_is_not_merged_again(self):
        self.use_mode()
        self.run_inline()
        old = make_document(self.world, boleto_fields(numero_documento="B-old"))
        ERPIntegrationAttempt.objects.create(
            document=old, idempotency_key="legacy", status=Status.SENT
        )
        invoice = make_document(self.world, invoice_fields(numero_nota="555"))
        pending = PaymentProcess.objects.create(invoice=invoice)
        pending.boletos.set([old])
        response = self.client.post(
            reverse("payment-process-confirm", args=[pending.id])
        )
        assert response.status_code == 409
        assert response.json()["code"] == "boleto_already_sent"


class ConfirmTests(ErpFlowTestCase):
    """Envio manual pela nota: depois de uma simulação, de uma correção ou de uma
    falha que pediu correção. O primeiro envio é o do match."""

    def setUp(self):
        super().setUp()
        self.use_mode(dry_run=True)
        self.run_inline()
        self.send()  # simulação: nada foi ao ERP

    def go_live(self):
        self.use_mode(dry_run=False)

    def test_the_first_send_comes_from_the_match_as_a_dry_run(self):
        assert self.attempt().status == Status.DRY_RUN
        assert self.reload().status == Document.Status.APPROVED
        assert self.write_session.calls == [] and self.read_session.calls == []
        dry = self.events("erp.dry_run").get()
        assert dry.payload["data"]["preview"]["amount"] == "1000.00"
        assert dry.payload["data"]["preview"]["attachments"] == ["nota.pdf", "boleto.pdf"]
        validate_event(dry.payload)

    def test_the_summary_before_sending_shows_what_will_be_launched(self):
        body = self.erp()
        assert body["state"] == "dry_run"
        assert body["can_confirm"] is True
        summary = body["summary"]
        assert summary["condominium"] == "Edifício Exemplo"
        assert summary["account"].startswith("2.1.02")
        assert summary["amount"] == "1000.00"
        assert summary["installments"] == [
            {"due_date": "2026-07-20", "amount": "1000.00"}
        ]

    def test_sending_records_who_and_when(self):
        self.go_live()
        response = self.confirm()
        assert response.status_code == 202, response.content
        assert self.reload().status == Document.Status.ERP_SENT
        assert self.attempt().external_id == "9001"
        assert len(self.expense_posts()) == 1
        recorded = self.events("erp.send.confirmed").get()
        assert recorded.payload["data"]["confirmed_by"] == "sender@erp.test"
        validate_event(recorded.payload)

    def test_a_sent_expense_is_visible_in_the_document_detail_and_the_dashboard(self):
        self.go_live()
        self.confirm()
        detail = self.client.get(
            reverse("document-detail", args=[self.document.id])
        ).json()
        assert detail["erp"]["state"] == "sent"
        assert detail["erp"]["external_id"] == "9001"
        assert self.erp()["attachments"]["status"] == "ok"
        rows = self.client.get(reverse("processes-dashboard")).json()["results"]
        assert {row["id"]: row["erp_state"] for row in rows}[
            str(self.document.id)
        ] == "sent"

    def test_sending_twice_never_posts_twice(self):
        self.go_live()
        self.confirm()
        again = self.confirm()
        assert again.status_code == 409
        assert again.json()["code"] == "already_sent"
        assert len(self.expense_posts()) == 1

    def test_user_without_the_permission_cannot_send_or_retry(self):
        self.authenticate("reviewer")  # documents.validate, mas sem erp.send
        assert self.confirm().status_code == 403
        assert self.retry().status_code == 403
        assert self.write_session.calls == []

    def test_the_status_endpoint_only_needs_to_view(self):
        self.authenticate("operator")  # só inbox.view
        assert (
            self.client.get(
                reverse("document-erp", args=[self.document.id])
            ).status_code
            == 200
        )

    def test_the_status_tells_the_screen_whether_this_user_can_send(self):
        assert self.erp()["can_send"] is True  # sender tem erp.send
        self.authenticate("reviewer")  # documents.validate, sem erp.send
        assert self.erp()["can_send"] is False
        self.authenticate("operator")
        assert self.erp()["can_send"] is False

    def test_the_embedded_detail_has_no_per_user_flag(self):
        detail = self.client.get(
            reverse("document-detail", args=[self.document.id])
        ).json()
        assert "can_send" not in detail["erp"]

    def test_invalid_expense_is_refused_with_every_problem_and_nothing_is_sent(self):
        self.go_live()
        self.set_field(self.boleto, "valor_boleto", "")
        self.set_field(self.boleto, "data_vencimento", "")
        response = self.confirm()
        assert response.status_code == 422
        body = response.json()
        assert body["code"] == "invalid"
        assert {e["code"] for e in body["errors"]} == {
            "amount_missing",
            "due_date_missing",
        }
        assert self.events("erp.send.confirmed").count() == 0
        assert self.write_session.calls == []

    def test_a_process_with_a_document_not_approved_cannot_be_sent(self):
        Document.objects.filter(pk=self.boleto.pk).update(
            status=Document.Status.VALIDATION_PENDING
        )
        response = self.confirm()
        assert response.status_code == 409
        assert response.json()["code"] == "documents_pending"


class FailureAndRetryTests(ErpFlowTestCase):
    def setUp(self):
        super().setUp()
        self.use_mode()
        self.run_inline()

    def fail_with_a_timeout(self):
        self.write_session.routes[("POST", "despesas")] = requests.ReadTimeout(
            "sem resposta"
        )
        assert self.send() is True

    def test_a_network_failure_is_recorded_as_retryable_with_a_wait(self):
        self.fail_with_a_timeout()
        assert self.reload().status == Document.Status.ERP_FAILED
        attempt = self.attempt()
        assert attempt.status == Status.FAILED
        assert attempt.retry_count == 1
        assert attempt.next_retry_at > timezone.now()
        body = self.erp()
        assert body["state"] == "failed"
        assert body["code"] == "network_error"
        assert body["retryable"] is True
        assert body["can_retry"] is False  # ainda dentro da espera
        assert body["next_retry_at"]
        assert "pode ou não ter sido aceito" in body["reason"]

    def test_retry_is_refused_before_the_wait_is_over_and_nothing_is_sent(self):
        self.fail_with_a_timeout()
        posts_before = len(self.write_session.posts())
        response = self.retry()
        assert response.status_code == 409
        assert response.json()["code"] == "wait"
        assert len(self.write_session.posts()) == posts_before

    def test_retry_after_the_wait_reconciles_instead_of_duplicating(self):
        self.fail_with_a_timeout()
        ERPIntegrationAttempt.objects.filter(pk=self.attempt().pk).update(
            next_retry_at=timezone.now() - timedelta(seconds=1)
        )
        # O ERP aceitou o envio anterior; só a resposta se perdeu.
        self.read_session.routes[("GET", "despesas")] = [
            expense("777", due="07/20/2026 00:00:00")
        ]
        posts_before = len(self.expense_posts())

        response = self.retry()
        assert response.status_code == 202, response.content
        assert self.reload().status == Document.Status.ERP_SENT
        assert self.attempt().external_id == "777"
        assert len(self.expense_posts()) == posts_before  # nenhuma despesa nova
        # A resposta perdida veio antes dos anexos: eles vão agora, para a 777.
        attach = [c for c in self.write_session.posts() if c["path"] == "anexar"]
        assert attach[-1]["params"]["ID_DESPESA_DES"] == "777"
        retried = self.events("erp.send.retried").get()
        assert retried.payload["data"]["confirmed_by"] == "sender@erp.test"
        validate_event(retried.payload)

    def test_the_failure_keeps_the_marker_and_fingerprint_for_the_next_try(self):
        self.fail_with_a_timeout()
        payload = self.attempt().response_payload
        assert STARTED_KEY in payload and payload[FINGERPRINT_KEY]

    def test_correcting_the_document_after_a_lost_response_is_caught_end_to_end(self):
        self.fail_with_a_timeout()
        self.set_field(self.document, "valor_nota", "1200,00")
        self.set_field(self.boleto, "valor_boleto", "1200,00")
        ERPIntegrationAttempt.objects.filter(pk=self.attempt().pk).update(
            next_retry_at=timezone.now() - timedelta(seconds=1)
        )
        posts_before = len(self.write_session.posts())

        assert self.retry().status_code == 202
        body = self.erp()
        assert body["code"] == "changed_after_unknown_send"
        assert body["retryable"] is False
        assert len(self.write_session.posts()) == posts_before

    def test_the_wait_grows_with_each_failure_and_attempts_run_out(self):
        waits = [erp_retry.next_retry_at(n, now=timezone.now()) for n in range(1, 6)]
        assert waits[4] is None  # esgotou na quinta
        spans = [(w - timezone.now()).total_seconds() for w in waits[:4]]
        assert spans == sorted(spans) and spans[0] < spans[3]

    def test_exhausted_attempts_cannot_be_retried(self):
        self.fail_with_a_timeout()
        ERPIntegrationAttempt.objects.filter(pk=self.attempt().pk).update(
            retry_count=erp_retry.MAX_ATTEMPTS, next_retry_at=None
        )
        response = self.retry()
        assert response.status_code == 409
        assert response.json()["code"] == "exhausted"
        assert self.erp()["exhausted"] is True

    def test_a_final_failure_asks_for_a_correction_and_cannot_be_retried(self):
        self.read_session.routes[
            ("GET", "fornecedores")
        ] = []  # fornecedor sem cadastro
        assert self.send() is True
        body = self.erp()
        assert body["state"] == "failed"
        assert body["code"] == "supplier_not_found"
        assert body["retryable"] is False
        assert "Cadastre o fornecedor" in body["reason"]
        response = self.retry()
        assert response.status_code == 409
        assert response.json()["code"] == "not_retryable"
        assert self.write_session.posts() == []

    def test_after_correcting_a_final_failure_the_analyst_sends_again(self):
        self.read_session.routes[("GET", "fornecedores")] = []
        self.send()
        self.read_session.routes[("GET", "fornecedores")] = [
            SUPPLIER_ROW
        ]  # cadastrado no ERP
        assert self.erp()["can_confirm"] is True
        assert self.confirm().status_code == 202
        assert self.reload().status == Document.Status.ERP_SENT

    def test_a_failure_is_not_sent_again_by_a_new_approval(self):
        self.read_session.routes[("GET", "fornecedores")] = []
        self.send()
        assert self.send() is False  # só o analista reenvia

    def test_a_retryable_failure_must_use_the_retry_not_the_confirmation(self):
        self.fail_with_a_timeout()
        response = self.confirm()
        assert response.status_code == 409
        assert response.json()["code"] == "use_retry"

    def test_expense_already_in_the_erp_is_reported_not_duplicated(self):
        self.read_session.routes[("GET", "despesas")] = [
            expense("555", due="07/20/2026 00:00:00")
        ]
        self.send()
        body = self.erp()
        assert body["code"] == "duplicate_in_erp"
        assert "555" in body["reason"]
        assert self.write_session.posts() == []


class QueueModeTests(ErpFlowTestCase):
    """AR-31: o pedido ao ERP vira um job `erp_dispatch` na mesma
    transação da transição, e quem envia é o worker."""

    def _erp_jobs(self):
        return list(
            ProcessingJob.objects.filter(
                tenant_schema=self.tenant.schema_name,
                document_id=self.document.id,
                step=ProcessingJob.Step.ERP_DISPATCH,
            )
        )

    def run_inline(self, *, inline_dispatch: bool = False):
        # Aqui o envio vai pela fila de verdade; só as sessões do ERP são falsas.
        super().run_inline(inline_dispatch=inline_dispatch)

    def _run_worker_once(self):
        worker = Worker(alive_file=None, reaper_interval=None)
        job = worker.claim_next("host:1:test")
        assert job is not None
        outcome = worker.run_job(job, "host:1:test")
        connection.set_tenant(self.tenant)
        return outcome

    def test_disabled_requests_without_enqueueing(self):
        make_settings(Mode.DISABLED)
        self.run_inline()
        self.send()
        assert self.reload().status == Document.Status.ERP_INTEGRATION_REQUESTED
        assert self._erp_jobs() == []
        assert self.dispatched == []

    def test_the_match_enqueues_the_event_and_the_worker_sends_it(self):
        self.use_mode()
        self.run_inline()

        assert self.send() is True

        assert self.reload().status == Document.Status.ERP_INTEGRATION_REQUESTED
        assert self.dispatched == []  # o pool em memória não foi chamado
        assert self.write_session.posts() == []
        [job] = self._erp_jobs()
        assert job.status == ProcessingJob.Status.QUEUED
        assert job.max_attempts == 1
        assert job.payload["event_type"] == "erp.integration.requested"
        assert job.payload["document_id"] == str(self.document.id)

        outcome = self._run_worker_once()

        assert outcome.status == ProcessingJob.Status.DONE
        assert self.reload().status == Document.Status.ERP_SENT
        assert self.attempt().external_id == "9001"
        assert len(self.expense_posts()) == 1

    def test_a_second_request_with_an_active_job_does_not_enqueue_again(self):
        make_settings(Mode.MOCK)
        self.run_inline()
        self.send()
        self.send()
        assert len(self._erp_jobs()) == 1

    def test_failing_enqueue_rolls_back_the_transition(self):
        make_settings(Mode.MOCK)
        self.run_inline()
        with (
            patch(
                "documents.services.erp_publisher.enqueue",
                side_effect=RuntimeError("boom"),
            ),
            pytest.raises(RuntimeError),
        ):
            self.send()
        assert self.reload().status == Document.Status.APPROVED
        assert self._erp_jobs() == []


class SettingsApiTests(ErpFlowTestCase):
    def setUp(self):
        super().setUp()
        self.authenticate("tenantAdmin")  # models.edit
        self.url = reverse("integration-settings")

    def test_dry_run_is_editable_and_defaults_to_on(self):
        assert self.client.get(self.url).json()["superlogica_dry_run"] is True
        response = self.client.patch(
            self.url, {"superlogica_dry_run": False}, format="json"
        )
        assert response.status_code == 200
        assert response.json()["superlogica_dry_run"] is False

    def test_live_enabled_cannot_be_changed_through_the_api(self):
        response = self.client.patch(
            self.url, {"superlogica_live_enabled": True}, format="json"
        )
        assert response.status_code == 200
        assert response.json()["superlogica_live_enabled"] is False

    def test_live_mode_is_refused_until_the_tenant_is_enabled(self):
        response = self.client.patch(
            self.url, {"superlogica_mode": "live"}, format="json"
        )
        assert response.status_code == 400
        assert IntegrationSettings.objects.get().superlogica_mode != Mode.LIVE


class LiveWritesCommandTests(ErpFlowTestCase):
    def run_command(self, *args):
        out = StringIO()
        call_command("erp_live_writes", *args, stdout=out)
        return out.getvalue()

    def config(self):
        connection.set_tenant(self.tenant)
        return IntegrationSettings.objects.get()

    def test_enabling_needs_the_tenant_slug_typed_back(self):
        make_settings(Mode.SANDBOX)
        with self.assertRaises(CommandError):
            self.run_command("--tenant", self.tenant.slug, "--enable")
        with self.assertRaises(CommandError):
            self.run_command(
                "--tenant", self.tenant.slug, "--enable", "--confirm", "outro"
            )
        assert self.config().superlogica_live_enabled is False

    def test_enable_then_disable(self):
        make_settings(Mode.SANDBOX)
        output = self.run_command(
            "--tenant", self.tenant.slug, "--enable", "--confirm", self.tenant.slug
        )
        assert "SUPERLOGICA_LIVE_WRITES" in output  # avisa das demais travas
        assert self.config().superlogica_live_enabled is True
        self.run_command("--tenant", self.tenant.slug, "--disable")
        assert self.config().superlogica_live_enabled is False

    def test_unknown_tenant(self):
        with self.assertRaises(CommandError):
            self.run_command("--tenant", "nao-existe", "--disable")


class ConsumerIdempotencyTests(ErpFlowTestCase):
    def test_processing_the_same_request_event_twice_sends_only_once(self):
        self.use_mode()
        self.run_inline()
        assert self.send() is True
        assert len(self.dispatched) == 1

        # O mesmo evento chega de novo (reentrega do barramento).
        again = consume_erp_integration_requested(self.dispatched[0])
        assert again is None
        assert len(self.expense_posts()) == 1
        assert (
            DocumentEvent.objects.filter(
                document=self.document, event_type="erp.integration.requested"
            ).count()
            == 1
        )
