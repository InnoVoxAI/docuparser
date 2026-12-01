from __future__ import annotations

import os
import tempfile
from unittest.mock import patch

from catalog.models import LayoutConfig, SchemaConfig
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from docuparse_orchestrator.context import orchestration_run
from docuparse_storage import LocalStorage, document_original_key
from jobqueue.models import ProcessingJob
from jobqueue.worker import Worker
from orchestrator.models import OrchestrationRun, TaskExecution
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken
from tenants.models import Tenant, UserProfile
from users.models import Permission, Role

from documents.models import Document, ValidationDecision
from documents.views import validation_decision_task


def _run_pipeline(document_id, tenant) -> None:
    """Enfileira o OCR e roda o worker até a fila esvaziar (o OCR encadeia a
    extração). Faz o papel do antigo `_run_document_processing` do pool."""
    from jobqueue.services import enqueue

    enqueue(document_id, ProcessingJob.Step.OCR, tenant_schema=tenant.schema_name)
    _drain_queue(tenant)


def _drain_queue(tenant) -> None:
    worker = Worker(alive_file=None, reaper_interval=None)
    while (job := worker.claim_next("host:1:test")) is not None:
        worker.run_job(job, "host:1:test")
    connection.set_tenant(tenant)


def _jwt_for(user, tenant) -> str:
    token = RefreshToken.for_user(user)
    token["tenant"] = tenant.slug
    return str(token.access_token)


class ProcessDashboardAPITests(TestCase):
    def setUp(self) -> None:
        self.client = APIClient()
        self.tenant = Tenant.objects.create(
            slug="tenant-process-dashboard", name="Tenant Process Dashboard"
        )
        connection.set_tenant(self.tenant)
        self.user = get_user_model().objects.create_user(
            username="operator", password="test"
        )
        role = Role.objects.create(name="Operador")
        role.permissions.set(
            [Permission.objects.create(code="operations.access", description="Ops")]
        )
        UserProfile.objects.create(user=self.user, tenant=self.tenant, role_ref=role)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {_jwt_for(self.user, self.tenant)}"
        )

        # Documento sem nenhuma execução — ex.: criado antes desta feature,
        # ou upload cujo auto-processamento nunca chegou a rodar.
        self.document_no_history = Document.objects.create(
            channel="manual",
            file_uri="local://placeholder",
            original_filename="no-history.pdf",
            content_type="application/pdf",
            size_bytes=10,
            status=Document.Status.RECEIVED,
        )

    def _create_document_with_file(self, storage_dir: str, filename: str) -> Document:
        document = Document.objects.create(
            channel="manual",
            file_uri="local://placeholder",
            original_filename=filename,
            content_type="application/pdf",
            size_bytes=10,
            status=Document.Status.RECEIVED,
        )
        stored = LocalStorage(storage_dir).put_bytes(
            document_original_key(self.tenant.slug, str(document.id)),
            b"%PDF fixture",
        )
        document.file_uri = stored.uri
        document.save(update_fields=["file_uri"])
        return document

    def test_queued_retry_runs_in_the_worker_and_shows_as_retry_run(self) -> None:
        """AR-31: o retry responde 202 e o worker grava a execução no run
        `retry_ocr` (encadeando a extração no mesmo run), atribuída a quem
        clicou."""
        with (
            tempfile.TemporaryDirectory() as storage_dir,
            patch.dict(os.environ, {"DOCUPARSE_LOCAL_STORAGE_DIR": storage_dir}),
            self.settings(DOCUPARSE_LOCAL_STORAGE_DIR=storage_dir),
        ):
            document = self._create_document_with_file(storage_dir, "queued.pdf")

            response = self.client.post(
                reverse("document-retry-step", args=[document.id, "ocr"])
            )
            assert response.status_code == 202, response.content
            job_id = response.json()["job_id"]

            worker = Worker(alive_file=None)
            with (
                patch("documents.services.ocr_processor.OCRClient") as ocr_client,
                patch(
                    "documents.services.ocr_processor.LangExtractClient"
                ) as langextract,
            ):
                ocr_client.return_value.process_document.return_value = {
                    "raw_text": "texto da fila",
                    "document_type": "digital_pdf",
                    "engine_used": "mock",
                }
                langextract.return_value.extract_with_schema.return_value = {
                    "fields": {},
                    "confidence": 0.5,
                }
                for _ in range(2):  # ocr, depois a extração encadeada
                    job = worker.claim_next("host:1:test")
                    assert job is not None
                    worker.run_job(job, "host:1:test")
            connection.set_tenant(self.tenant)

            assert ProcessingJob.objects.get(id=job_id).status == "done"
            pipeline = self.client.get(
                reverse("document-pipeline", args=[document.id])
            ).json()
            ocr_step = next(s for s in pipeline["steps"] if s["key"] == "ocr")
            assert ocr_step["status"] == "OK"
            assert ocr_step["executions"][0]["run_name"] == "retry_ocr"
            assert ocr_step["executions"][0]["triggered_by"] == self.user.username
            assert (
                OrchestrationRun.objects.filter(
                    document_id=document.id, name="retry_ocr"
                ).count()
                == 1
            )

    def test_dashboard_reflects_full_pipeline_and_can_retry(self) -> None:
        with (
            tempfile.TemporaryDirectory() as storage_dir,
            patch.dict(os.environ, {"DOCUPARSE_LOCAL_STORAGE_DIR": storage_dir}),
            self.settings(DOCUPARSE_LOCAL_STORAGE_DIR=storage_dir),
        ):
            # Com schema: sem ele a extração é pulada e a etapa fica SKIPPED
            # (AR-90), coberto em test_extraction_without_schema_is_skipped_not_ok.
            schema = SchemaConfig.objects.create(
                schema_id="generico", version="v1", definition={"fields": ["valor"]}
            )
            LayoutConfig.objects.create(
                layout="generico_padrao", document_type="", schema_config=schema
            )
            document_ok = self._create_document_with_file(storage_dir, "ok.pdf")
            document_ok.layout = "generico_padrao"
            document_ok.save(update_fields=["layout"])
            document_error = self._create_document_with_file(storage_dir, "error.pdf")

            with (
                patch("documents.services.ocr_processor.OCRClient") as ocr_client_class,
                patch(
                    "documents.services.ocr_processor.LangExtractClient"
                ) as langextract_class,
            ):
                ocr_client_class.return_value.process_document.return_value = {
                    "raw_text": "algum texto",
                    "document_type": "digital_pdf",
                    "engine_used": "mock",
                }
                langextract_class.return_value.extract_with_schema.return_value = {
                    "fields": {},
                    "confidence": 0.5,
                    "requires_human_validation": True,
                }
                _run_pipeline(document_ok.id, self.tenant)

            with orchestration_run(
                "document_validation",
                document_id=str(document_ok.id),
                triggered_by=self.user.username,
            ):
                validation_decision_task(
                    document_ok.id,
                    ValidationDecision.Decision.APPROVED,
                    "",
                    {},
                    self.user.id,
                )

            with patch(
                "documents.services.ocr_processor.OCRClient"
            ) as ocr_client_class_error:
                ocr_client_class_error.return_value.process_document.side_effect = (
                    RuntimeError("backend-ocr indisponível")
                )
                _run_pipeline(document_error.id, self.tenant)

            # --- lista da sidebar ---
            list_response = self.client.get(reverse("processes-dashboard"))
            assert list_response.status_code == 200
            by_id = {row["id"]: row for row in list_response.json()["results"]}
            assert by_id[str(document_error.id)]["has_error"] is True
            assert by_id[str(document_ok.id)]["has_error"] is False
            assert by_id[str(self.document_no_history.id)]["has_error"] is False
            assert by_id[str(document_error.id)]["current_stage"] == "ocr"
            assert by_id[str(document_ok.id)]["current_stage"] == "validation_decision"
            assert (
                by_id[str(self.document_no_history.id)]["current_stage"] == "register"
            )

            # --- detalhe: sem histórico ---
            no_history_response = self.client.get(
                reverse("document-pipeline", args=[self.document_no_history.id])
            )
            no_history_steps = {
                s["key"]: s for s in no_history_response.json()["steps"]
            }
            assert no_history_steps["register"]["status"] == "OK"
            assert no_history_steps["ocr"]["status"] == "PENDING"
            assert no_history_steps["ocr"]["executions"] == []
            assert no_history_steps["validation_decision"]["status"] == "PENDING"

            # --- detalhe: pipeline completo ---
            ok_response = self.client.get(
                reverse("document-pipeline", args=[document_ok.id])
            )
            ok_steps = {s["key"]: s for s in ok_response.json()["steps"]}
            assert ok_steps["ocr"]["status"] == "OK"
            assert ok_steps["ocr"]["retryable"] is True
            assert ok_steps["extraction"]["status"] == "OK"
            assert ok_steps["validation_decision"]["status"] == "OK"
            assert ok_steps["validation_decision"]["retryable"] is False

            # automatic pipeline run: no human triggered it
            assert ok_steps["ocr"]["executions"][0]["triggered_by"] is None
            assert ok_steps["extraction"]["executions"][0]["triggered_by"] is None
            # validation is always a human decision
            assert (
                ok_steps["validation_decision"]["executions"][0]["triggered_by"]
                == self.user.username
            )

            # --- detalhe: falha de OCR ---
            error_response = self.client.get(
                reverse("document-pipeline", args=[document_error.id])
            )
            error_steps = {s["key"]: s for s in error_response.json()["steps"]}
            assert error_steps["ocr"]["status"] == "ERROR"
            assert error_steps["ocr"]["executions"][0]["error_message"]
            assert error_steps["extraction"]["status"] == "PENDING"

            # --- retry manual do step com erro ---
            with (
                patch(
                    "documents.services.ocr_processor.OCRClient"
                ) as ocr_client_class_retry,
                patch(
                    "documents.services.ocr_processor.LangExtractClient"
                ) as langextract_retry,
            ):
                ocr_client_class_retry.return_value.process_document.return_value = {
                    "raw_text": "recuperado",
                    "document_type": "digital_pdf",
                    "engine_used": "mock",
                }
                langextract_retry.return_value.extract_with_schema.return_value = {
                    "fields": {},
                    "confidence": 0.5,
                }
                retry_response = self.client.post(
                    reverse("document-retry-step", args=[document_error.id, "ocr"])
                )
                assert retry_response.status_code == 202, retry_response.content
                _drain_queue(self.tenant)

            after_retry = self.client.get(
                reverse("document-pipeline", args=[document_error.id])
            )
            ocr_step_after_retry = next(
                s for s in after_retry.json()["steps"] if s["key"] == "ocr"
            )
            assert len(ocr_step_after_retry["executions"]) == 2
            assert ocr_step_after_retry["status"] == "OK"
            # newest execution first: the manual retry, attributed to the caller
            assert (
                ocr_step_after_retry["executions"][0]["triggered_by"]
                == self.user.username
            )
            assert ocr_step_after_retry["executions"][0]["run_name"] == "retry_ocr"
            # the original automatic attempt stays untouched
            assert ocr_step_after_retry["executions"][1]["triggered_by"] is None

            # --- retry recusado pra validation_decision ---
            rejected = self.client.post(
                reverse(
                    "document-retry-step", args=[document_ok.id, "validation_decision"]
                )
            )
            assert rejected.status_code == 400

        assert OrchestrationRun.objects.filter(
            document_id=document_ok.id, name="document_processing"
        ).exists()
        assert OrchestrationRun.objects.filter(
            document_id=document_ok.id, name="document_validation"
        ).exists()
        # OCR com erro, o retry do OCR e a extração que o retry encadeia.
        assert (
            TaskExecution.objects.filter(
                orchestration_run__document_id=document_error.id
            ).count()
            == 3
        )

    def test_list_filters_by_fail_pending_completed_and_stage(self) -> None:
        # self.document_no_history: RECEIVED, no execution -> pending + register

        document_approved = Document.objects.create(
            channel="manual",
            file_uri="local://placeholder",
            original_filename="approved.pdf",
            content_type="application/pdf",
            size_bytes=10,
            status=Document.Status.VALIDATION_PENDING,
        )
        with orchestration_run(
            "document_validation",
            document_id=str(document_approved.id),
            triggered_by=self.user.username,
        ):
            validation_decision_task(
                document_approved.id,
                ValidationDecision.Decision.APPROVED,
                "",
                {},
                self.user.id,
            )

        with (
            tempfile.TemporaryDirectory() as storage_dir,
            patch.dict(os.environ, {"DOCUPARSE_LOCAL_STORAGE_DIR": storage_dir}),
            self.settings(DOCUPARSE_LOCAL_STORAGE_DIR=storage_dir),
        ):
            document_failed = self._create_document_with_file(storage_dir, "failed.pdf")
            with patch(
                "documents.services.ocr_processor.OCRClient"
            ) as ocr_client_class:
                ocr_client_class.return_value.process_document.side_effect = (
                    RuntimeError("indisponível")
                )
                _run_pipeline(document_failed.id, self.tenant)

            def ids_for(**params) -> set[str]:
                response = self.client.get(reverse("processes-dashboard"), params)
                assert response.status_code == 200, response.json()
                return {row["id"] for row in response.json()["results"]}

            # A falha definitiva do OCR na fila leva document_failed a
            # OCR_FAILED (AR-33), que não é "pending": só aparece em "fail".
            assert ids_for(filter="pending") == {str(self.document_no_history.id)}
            assert ids_for(filter="completed") == {str(document_approved.id)}
            assert ids_for(filter="fail") == {str(document_failed.id)}
            assert ids_for(stage="register") == {str(self.document_no_history.id)}
            assert ids_for(stage="validation_decision") == {str(document_approved.id)}
            assert ids_for(stage="ocr") == {str(document_failed.id)}

            assert (
                self.client.get(
                    reverse("processes-dashboard"), {"filter": "bogus"}
                ).status_code
                == 400
            )
            assert (
                self.client.get(
                    reverse("processes-dashboard"), {"stage": "bogus"}
                ).status_code
                == 400
            )

    def test_business_status_label_and_status_group_filter(self) -> None:
        """A coluna Status da Visão Geral mostra um dos 4 rótulos "de negócio"
        (não o Document.Status técnico), e `status_group` filtra por eles."""
        document_validating = Document.objects.create(
            channel="manual",
            file_uri="local://placeholder",
            original_filename="validating.pdf",
            content_type="application/pdf",
            size_bytes=10,
            status=Document.Status.VALIDATION_PENDING,
        )
        document_classifying = Document.objects.create(
            channel="manual",
            file_uri="local://placeholder",
            original_filename="classifying.pdf",
            content_type="application/pdf",
            size_bytes=10,
            status=Document.Status.APPROVED,
        )

        with (
            tempfile.TemporaryDirectory() as storage_dir,
            patch.dict(os.environ, {"DOCUPARSE_LOCAL_STORAGE_DIR": storage_dir}),
            self.settings(DOCUPARSE_LOCAL_STORAGE_DIR=storage_dir),
        ):
            document_failed = self._create_document_with_file(storage_dir, "failed.pdf")
            with patch(
                "documents.services.ocr_processor.OCRClient"
            ) as ocr_client_class:
                ocr_client_class.return_value.process_document.side_effect = (
                    RuntimeError("indisponível")
                )
                _run_pipeline(document_failed.id, self.tenant)

            response = self.client.get(reverse("processes-dashboard"))
            assert response.status_code == 200
            labels = {
                row["id"]: row["status_label"] for row in response.json()["results"]
            }
            assert labels[str(self.document_no_history.id)] == "Em Fila"
            assert labels[str(document_validating.id)] == "Aguardando validação"
            assert labels[str(document_classifying.id)] == "Aguardando classificação"
            assert labels[str(document_failed.id)] == "Erro"

            def ids_for(**params) -> set[str]:
                res = self.client.get(reverse("processes-dashboard"), params)
                assert res.status_code == 200, res.json()
                return {row["id"] for row in res.json()["results"]}

            assert ids_for(status_group="erro") == {str(document_failed.id)}
            assert ids_for(status_group="aguardando_validacao") == {
                str(document_validating.id)
            }
            assert ids_for(status_group="aguardando_classificacao") == {
                str(document_classifying.id)
            }
            assert ids_for(
                status_group="aguardando_validacao,aguardando_classificacao"
            ) == {str(document_validating.id), str(document_classifying.id)}
            assert (
                self.client.get(
                    reverse("processes-dashboard"), {"status_group": "bogus"}
                ).status_code
                == 400
            )

            # A caixa "Classificação" nunca aparece como concluída: a
            # classificação corre fora da plataforma. Mesmo num documento já
            # aprovado ("Aguardando classificação"), o step fica PENDING — o
            # frontend deriva o estado "em andamento" de validation == OK.
            classifying_steps = {
                s["key"]: s
                for s in self.client.get(
                    reverse("document-pipeline", args=[document_classifying.id])
                ).json()["steps"]
            }
            assert classifying_steps["classification"]["status"] == "PENDING"
            assert classifying_steps["validation_decision"]["status"] == "OK"
            validating_steps = {
                s["key"]: s
                for s in self.client.get(
                    reverse("document-pipeline", args=[document_validating.id])
                ).json()["steps"]
            }
            assert validating_steps["classification"]["status"] == "PENDING"
            # Regressão: sem TaskExecution registrada, os steps anteriores à
            # etapa atual do documento (VALIDATION_PENDING) não podem aparecer
            # como PENDING — senão o breakdown mostra "Em fila / Ingestão"
            # ainda em andamento num processo que já está "Aguardando validação".
            assert validating_steps["ocr"]["status"] == "OK"
            assert validating_steps["extraction"]["status"] == "OK"
            assert validating_steps["validation_decision"]["status"] == "PENDING"

    def test_processes_dashboard_allows_inbox_view_permission(self) -> None:
        """A Visão Geral é a página inicial do app: um operador com apenas
        `inbox.view` (sem `operations.access`) precisa conseguir abri-la."""
        operator = get_user_model().objects.create_user(
            username="inbox-only", password="test"
        )
        role = Role.objects.create(name="InboxOnly")
        role.permissions.set(
            [Permission.objects.create(code="inbox.view", description="Inbox")]
        )
        UserProfile.objects.create(user=operator, tenant=self.tenant, role_ref=role)
        client = APIClient()
        client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {_jwt_for(operator, self.tenant)}"
        )

        assert client.get(reverse("processes-dashboard")).status_code == 200
        assert (
            client.get(
                reverse("document-pipeline", args=[self.document_no_history.id])
            ).status_code
            == 200
        )

    def test_last_status_change_at_reflects_most_recent_transition(self) -> None:
        """ "Última atualização" (coluna nova da tabela de Processos) precisa
        acompanhar a transição de fase mais recente detectada pelo backend —
        não um timestamp estático de quando o documento foi criado."""

        def row_for(document_id) -> dict:
            response = self.client.get(reverse("processes-dashboard"))
            assert response.status_code == 200
            return {r["id"]: r for r in response.json()["results"]}[str(document_id)]

        # Sem nenhuma TaskExecution ainda ("em fila"): cai no received_at.
        no_history = row_for(self.document_no_history.id)
        assert (
            no_history["last_status_change_at"]
            == self.document_no_history.received_at.isoformat()
        )

        with (
            tempfile.TemporaryDirectory() as storage_dir,
            patch.dict(os.environ, {"DOCUPARSE_LOCAL_STORAGE_DIR": storage_dir}),
            self.settings(DOCUPARSE_LOCAL_STORAGE_DIR=storage_dir),
        ):
            document = self._create_document_with_file(storage_dir, "transitions.pdf")
            with (
                patch("documents.services.ocr_processor.OCRClient") as ocr_client_class,
                patch(
                    "documents.services.ocr_processor.LangExtractClient"
                ) as langextract_class,
            ):
                ocr_client_class.return_value.process_document.return_value = {
                    "raw_text": "algum texto",
                    "document_type": "digital_pdf",
                    "engine_used": "mock",
                }
                langextract_class.return_value.extract_with_schema.return_value = {
                    "fields": {},
                    "confidence": 0.5,
                    "requires_human_validation": True,
                }
                _run_pipeline(document.id, self.tenant)

            # Transição 1: "em fila" -> "aguardando validação" (ocr+extração
            # rodaram; a task mais recente é a extração).
            extraction_task = TaskExecution.objects.filter(
                orchestration_run__document_id=document.id, task_name="extraction"
            ).latest("created_at")
            after_extraction = row_for(document.id)
            assert (
                after_extraction["last_status_change_at"]
                == extraction_task.created_at.isoformat()
            )
            assert (
                after_extraction["last_status_change_at"]
                != no_history["last_status_change_at"]
            )

            # Transição 2: "aguardando validação" -> "aguardando classificação"
            # (decisão humana registrada).
            with orchestration_run(
                "document_validation",
                document_id=str(document.id),
                triggered_by=self.user.username,
            ):
                validation_decision_task(
                    document.id,
                    ValidationDecision.Decision.APPROVED,
                    "",
                    {},
                    self.user.id,
                )
            validation_task = TaskExecution.objects.filter(
                orchestration_run__document_id=document.id,
                task_name="validation_decision",
            ).latest("created_at")
            after_validation = row_for(document.id)
            assert (
                after_validation["last_status_change_at"]
                == validation_task.created_at.isoformat()
            )
            assert (
                after_validation["last_status_change_at"]
                != after_extraction["last_status_change_at"]
            )

    def test_ordering_by_filename_status_and_last_update(self) -> None:
        """`?ordering=<campo>` (prefixo '-' = descendente) ordena a tabela de
        Processos pelas colunas clicáveis: nome do arquivo, status "de
        negócio" (em_fila < aguardando_validacao < aguardando_classificacao <
        erro) e última atualização."""
        doc_b = Document.objects.create(
            channel="manual",
            file_uri="local://placeholder",
            original_filename="b-boleto.pdf",
            content_type="application/pdf",
            size_bytes=10,
            status=Document.Status.VALIDATION_PENDING,
        )
        doc_a = Document.objects.create(
            channel="manual",
            file_uri="local://placeholder",
            original_filename="a-nota.pdf",
            content_type="application/pdf",
            size_bytes=10,
            status=Document.Status.RECEIVED,
        )
        doc_c = Document.objects.create(
            channel="manual",
            file_uri="local://placeholder",
            original_filename="c-recibo.pdf",
            content_type="application/pdf",
            size_bytes=10,
            status=Document.Status.APPROVED,
        )
        # self.document_no_history (setUp): "no-history.pdf", RECEIVED, mais
        # antigo que os 3 acima (criado antes deles).

        def ids_for(ordering: str) -> list[str]:
            response = self.client.get(
                reverse("processes-dashboard"), {"ordering": ordering}
            )
            assert response.status_code == 200, response.json()
            return [row["id"] for row in response.json()["results"]]

        # --- por nome de arquivo ---
        filenames = {
            str(doc_a.id): "a-nota.pdf",
            str(doc_b.id): "b-boleto.pdf",
            str(doc_c.id): "c-recibo.pdf",
            str(self.document_no_history.id): "no-history.pdf",
        }
        ascending_ids = ids_for("original_filename")
        assert [filenames[i] for i in ascending_ids] == sorted(filenames.values())
        assert ids_for("-original_filename") == list(reversed(ascending_ids))

        # --- por status "de negócio" ---
        # a-nota/no-history = em_fila (RECEIVED), b-boleto = aguardando_validacao,
        # c-recibo = aguardando_classificacao (APPROVED). a-nota e no-history
        # empatam no rank (em_fila) — desempate estável por received_at é o
        # mesmo nos dois sentidos, então comparamos por grupo (índice), não a
        # lista inteira invertida (isso quebraria só por causa do empate).
        ranked = ids_for("status_label")
        assert ranked.index(str(doc_a.id)) < ranked.index(str(doc_b.id))
        assert ranked.index(str(self.document_no_history.id)) < ranked.index(
            str(doc_b.id)
        )
        assert ranked.index(str(doc_b.id)) < ranked.index(str(doc_c.id))

        ranked_desc = ids_for("-status_label")
        assert ranked_desc.index(str(doc_c.id)) < ranked_desc.index(str(doc_b.id))
        assert ranked_desc.index(str(doc_b.id)) < ranked_desc.index(str(doc_a.id))
        assert ranked_desc.index(str(doc_b.id)) < ranked_desc.index(
            str(self.document_no_history.id)
        )

        # --- por última atualização (nenhum tem TaskExecution -> cai no
        # received_at, que segue a ordem de criação) ---
        expected_oldest_first = [
            str(self.document_no_history.id),
            str(doc_b.id),
            str(doc_a.id),
            str(doc_c.id),
        ]
        assert ids_for("last_status_change_at") == expected_oldest_first
        assert ids_for("-last_status_change_at") == list(
            reversed(expected_oldest_first)
        )

        # --- inválido ---
        assert (
            self.client.get(
                reverse("processes-dashboard"), {"ordering": "bogus"}
            ).status_code
            == 400
        )

    def test_successful_executions_carry_their_output_in_payload(self) -> None:
        """Not just error logs — a successful attempt's output (what OCR/
        extraction actually produced) must be visible in the dashboard too."""
        schema = SchemaConfig.objects.create(
            schema_id="boleto", version="v1", definition={"fields": ["valor"]}
        )
        LayoutConfig.objects.create(
            layout="boleto_padrao", document_type="", schema_config=schema
        )

        with (
            tempfile.TemporaryDirectory() as storage_dir,
            patch.dict(os.environ, {"DOCUPARSE_LOCAL_STORAGE_DIR": storage_dir}),
            self.settings(DOCUPARSE_LOCAL_STORAGE_DIR=storage_dir),
        ):
            document = self._create_document_with_file(storage_dir, "output.pdf")
            document.layout = "boleto_padrao"
            document.save(update_fields=["layout"])

            with (
                patch("documents.services.ocr_processor.OCRClient") as ocr_client_class,
                patch(
                    "documents.services.ocr_processor.LangExtractClient"
                ) as langextract_class,
            ):
                ocr_client_class.return_value.process_document.return_value = {
                    "raw_text": "valor R$ 123,45",
                    "document_type": "digital_pdf",
                    "engine_used": "mock",
                }
                langextract_class.return_value.extract_with_schema.return_value = {
                    "fields": {"valor": "R$ 123,45"},
                    "confidence": 0.87,
                    "requires_human_validation": True,
                }
                _run_pipeline(document.id, self.tenant)

            response = self.client.get(reverse("document-pipeline", args=[document.id]))
            steps = {s["key"]: s for s in response.json()["steps"]}

            ocr_payload = steps["ocr"]["executions"][0]["payload"]
            assert ocr_payload["document_type"] == "digital_pdf"
            assert ocr_payload["raw_text_uri"]

            extraction_payload = steps["extraction"]["executions"][0]["payload"]
            assert extraction_payload["schema_id"] == "boleto"
            assert extraction_payload["confidence"] == 0.87
            assert extraction_payload["fields"] == {"valor": "R$ 123,45"}

    def test_pipeline_marks_validation_step_rejected_not_ok(self) -> None:
        """The validation_decision TASK succeeds even when the human rejects
        the document (it did exactly what it was asked) — but the diagram
        box represents the business outcome, so it must show red/REJECTED,
        not green/OK, when the document was rejected."""
        document = Document.objects.create(
            channel="manual",
            file_uri="local://placeholder",
            original_filename="rejected.pdf",
            content_type="application/pdf",
            size_bytes=10,
            status=Document.Status.VALIDATION_PENDING,
        )
        with orchestration_run(
            "document_validation",
            document_id=str(document.id),
            triggered_by=self.user.username,
        ):
            result = validation_decision_task(
                document.id,
                ValidationDecision.Decision.REJECTED,
                "Documento ilegível",
                {},
                self.user.id,
            )
        assert result.status == "ok"

        response = self.client.get(reverse("document-pipeline", args=[document.id]))
        step = next(
            s for s in response.json()["steps"] if s["key"] == "validation_decision"
        )
        assert step["status"] == "REJECTED"
        # the underlying execution stays OK — the task itself did not fail
        assert step["executions"][0]["status"] == "OK"
        # the rejection reason must be visible in the execution's payload
        assert (
            step["executions"][0]["payload"]["decision"]
            == ValidationDecision.Decision.REJECTED
        )
        assert step["executions"][0]["payload"]["notes"] == "Documento ilegível"
        # internal id, no value to the dashboard user — must not leak through
        assert "validation_decision_id" not in step["executions"][0]["payload"]

    def test_extraction_without_schema_is_skipped_not_ok(self) -> None:
        """AR-90: sem schema, a extração termina sem chamar o LLM. O job fica
        `done`, mas com `payload.outcome`, e a etapa aparece SKIPPED (não OK)."""
        with (
            tempfile.TemporaryDirectory() as storage_dir,
            patch.dict(os.environ, {"DOCUPARSE_LOCAL_STORAGE_DIR": storage_dir}),
            self.settings(DOCUPARSE_LOCAL_STORAGE_DIR=storage_dir),
        ):
            document = self._create_document_with_file(storage_dir, "sem-schema.pdf")

            with (
                patch("documents.services.ocr_processor.OCRClient") as ocr_client_class,
                patch(
                    "documents.services.ocr_processor.LangExtractClient"
                ) as langextract_class,
            ):
                ocr_client_class.return_value.process_document.return_value = {
                    "raw_text": "capítulo 1, era uma vez",
                    "document_type": "digital_pdf",
                    "engine_used": "mock",
                }
                _run_pipeline(document.id, self.tenant)
                langextract_class.return_value.extract_with_schema.assert_not_called()

            job = ProcessingJob.objects.get(
                document_id=document.id, step=ProcessingJob.Step.EXTRACTION
            )
            assert job.status == "done"
            assert job.payload["outcome"] == "skipped_no_schema"

            document.refresh_from_db()
            assert document.status == Document.Status.OCR_COMPLETED

            response = self.client.get(reverse("document-pipeline", args=[document.id]))
            steps = {s["key"]: s for s in response.json()["steps"]}
            assert steps["ocr"]["status"] == "OK"
            assert steps["extraction"]["status"] == "SKIPPED"
            execution = steps["extraction"]["executions"][0]
            assert execution["status"] == "OK"
            assert execution["payload"]["outcome"] == "skipped_no_schema"
            assert execution["payload"]["document_type"] == "digital_pdf"

    def test_pipeline_exposes_the_active_job_of_each_step(self) -> None:
        """AR-91: um retry na fila ainda não tem TaskExecution. O pipeline
        expõe o job ativo para o front não mostrar o erro antigo como atual."""
        from jobqueue.services import enqueue

        job, _ = enqueue(
            self.document_no_history,
            ProcessingJob.Step.EXTRACTION,
            triggered_by=self.user.username,
        )

        response = self.client.get(
            reverse("document-pipeline", args=[self.document_no_history.id])
        )
        steps = {s["key"]: s for s in response.json()["steps"]}
        assert steps["ocr"]["active_job"] is None
        active = steps["extraction"]["active_job"]
        assert active["id"] == job.id
        assert active["status"] == "queued"
        assert active["triggered_by"] == self.user.username
        assert "active_job" not in steps["register"]

        ProcessingJob.objects.filter(id=job.id).update(status="done")
        response = self.client.get(
            reverse("document-pipeline", args=[self.document_no_history.id])
        )
        steps = {s["key"]: s for s in response.json()["steps"]}
        assert steps["extraction"]["active_job"] is None

    def test_retry_rejects_when_one_is_already_running_for_the_same_step(self) -> None:
        """Regression: a slow retry that the client gives up on and re-fires
        must not stack a second job for the same document (409 with the
        active job, AR-31)."""
        from jobqueue.services import enqueue

        active, _ = enqueue(self.document_no_history, ProcessingJob.Step.OCR)

        response = self.client.post(
            reverse("document-retry-step", args=[self.document_no_history.id, "ocr"])
        )

        assert response.status_code == 409
        assert response.json()["job_id"] == active.id
        assert (
            ProcessingJob.objects.filter(
                document_id=self.document_no_history.id
            ).count()
            == 1
        )

    def test_processes_endpoints_require_operations_access(self) -> None:
        unprivileged = get_user_model().objects.create_user(
            username="no-access", password="test"
        )
        role = Role.objects.create(name="SemAcesso")
        UserProfile.objects.create(user=unprivileged, tenant=self.tenant, role_ref=role)
        client = APIClient()
        client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {_jwt_for(unprivileged, self.tenant)}"
        )

        assert client.get(reverse("processes-dashboard")).status_code == 403
        assert client.get(reverse("processes-stats")).status_code == 403
        assert (
            client.get(
                reverse("document-pipeline", args=[self.document_no_history.id])
            ).status_code
            == 403
        )

    def test_stats_endpoint_aggregates_status_stage_errors_and_volume(self) -> None:
        Document.objects.create(
            channel="manual",
            file_uri="local://placeholder",
            original_filename="validating.pdf",
            content_type="application/pdf",
            size_bytes=10,
            status=Document.Status.VALIDATION_PENDING,
        )
        document_approved = Document.objects.create(
            channel="manual",
            file_uri="local://placeholder",
            original_filename="approved.pdf",
            content_type="application/pdf",
            size_bytes=10,
            status=Document.Status.VALIDATION_PENDING,
        )
        with orchestration_run(
            "document_validation",
            document_id=str(document_approved.id),
            triggered_by=self.user.username,
        ):
            validation_decision_task(
                document_approved.id,
                ValidationDecision.Decision.APPROVED,
                "",
                {},
                self.user.id,
            )

        with (
            tempfile.TemporaryDirectory() as storage_dir,
            patch.dict(os.environ, {"DOCUPARSE_LOCAL_STORAGE_DIR": storage_dir}),
            self.settings(DOCUPARSE_LOCAL_STORAGE_DIR=storage_dir),
        ):
            document_failed = self._create_document_with_file(storage_dir, "failed.pdf")
            with patch(
                "documents.services.ocr_processor.OCRClient"
            ) as ocr_client_class:
                ocr_client_class.return_value.process_document.side_effect = (
                    RuntimeError("indisponível")
                )
                _run_pipeline(document_failed.id, self.tenant)

            response = self.client.get(reverse("processes-stats"))
            assert response.status_code == 200
            stats = response.json()

            # self.document_no_history (RECEIVED) + os 3 criados aqui = 4
            assert stats["total"] == 4
            assert stats["by_status"]["erro"] == 1
            assert stats["by_status"]["aguardando_validacao"] == 1
            assert stats["by_status"]["aguardando_classificacao"] == 1
            assert stats["by_status"]["em_fila"] == 1
            assert sum(stats["by_status"].values()) == 4

            assert stats["by_stage"]["register"] == 1  # no_history
            assert stats["by_stage"]["ocr"] == 1  # failed, parou no OCR
            assert stats["by_stage"]["validation_decision"] == 1  # validating
            assert stats["by_stage"]["classification"] == 1  # approved

            assert stats["errors"]["documents_with_error"] == 1
            assert stats["errors"]["by_step"]  # ao menos uma etapa com erro
            assert stats["errors"]["by_type"]

            assert stats["validation"]["approved"] == 1
            assert stats["validation"]["rejected"] == 0

            # todos criados agora → caem nas 3 janelas
            assert stats["volume"]["last_24h"] == 4
            assert stats["volume"]["last_7d"] == 4
            assert stats["volume"]["last_30d"] == 4
