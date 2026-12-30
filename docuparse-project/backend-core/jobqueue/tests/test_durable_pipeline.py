"""Testes de ponta a ponta da fila durável (AR-36).

Postgres real, tenants reais e o código de verdade do OCR, da extração e do
conector do ERP. Só as fronteiras são falsas:

- backend-ocr e langextract: `requests.request` (o ponto único de
  `documents/services/service_errors.request_json`) responde por URL, conta as
  chamadas e anota o schema ativo em cada uma. Assim a classificação real de
  400 (permanente) e 503 (transitório) entra no teste;
- Superlógica: as sessões falsas de `erp_export/tests/helpers.py`;
- storage: `LocalStorage` num diretório temporário.

`TransactionTestCase`, como em `jobqueue/tests/test_reaper.py`: os cenários
usam threads (cada uma com a sua conexão) e o reaper compara o heartbeat com
`clock_timestamp()`.

O "worker morto" é um `run_job` numa thread, sem a thread de heartbeat e com
um `locked_by` de outro host (o heartbeat de um `Worker` atualiza os jobs cujo
`locked_by` começa com o `hostname:pid` dele, e os dois workers rodam no mesmo
processo). Ele fica preso na chamada externa até o teste soltá-lo.
"""

from __future__ import annotations

import os
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest import mock
from uuid import UUID, uuid4

import requests
from catalog.models import LayoutConfig, SchemaConfig
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from documents.models import Document, IntegrationSettings
from documents.services import event_consumers, service_errors
from documents.services.erp_publisher import publish_erp_integration_requested
from documents.tests.test_duplicate_sha256 import _payload
from docuparse_storage import document_ocr_raw_text_key, document_original_key
from docuparse_storage.factory import get_storage
from erp_export import payload as erp_payload
from erp_export.policy import LIVE_WRITES_ENV, SANDBOX_HOSTS_ENV
from erp_export.tests.helpers import (
    SANDBOX_HOST,
    SANDBOX_URL,
    SUPPLIER_CNPJ,
    FakeSession,
    boleto_fields,
    confirm_payment,
    invoice_fields,
    make_document,
    make_settings,
    make_world,
    save_fake_tokens,
)
from erp_export.tests.test_lookup import reader
from erp_export.writer import SuperlogicaWriter
from orchestrator.models import OrchestrationRun, TaskExecution
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken
from tenants.models import Tenant, UserProfile
from users.models import Permission, Role

from jobqueue.models import ProcessingJob
from jobqueue.reaper import HEARTBEAT_LOST
from jobqueue.services import enqueue
from jobqueue.tests.test_worker import _MidRng
from jobqueue.worker import Worker

Step = ProcessingJob.Step
Status = ProcessingJob.Status
DocStatus = Document.Status

SERVICE_TOKEN = "e2e-secret"
SCHEMA_ID = "e2e_boleto"
LAYOUT = "e2e_layout"
# Outro host: o heartbeat do worker B (mesmo processo) não renova este job.
DEAD_WORKER = "dead-host:1:jobqueue-worker-1"
DRAIN_WORKER = "drain-host:1:jobqueue-worker-1"
SHA = "c" * 64


class _ZeroRng:
    """Backoff zero: o job devolvido pelo reaper volta na hora."""

    def uniform(self, a: float, b: float) -> float:
        return 0.0


class _Response:
    def __init__(self, status_code: int, body: dict | None = None) -> None:
        self.status_code = status_code
        self._body = body or {}
        self.text = f"HTTP {status_code}"

    def json(self) -> dict:
        return self._body


class _Gate:
    """Prende quem chama até o teste soltar; depois levanta `then`."""

    def __init__(self, then: Exception) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.then = then

    def __call__(self, **_: Any) -> Any:
        self.entered.set()
        assert self.release.wait(30), "o teste não soltou a chamada presa"
        raise self.then


class FakeServices:
    """backend-ocr e langextract falsos, no lugar de `requests.request`.

    Cada roteiro (`ocr`, `extract`) é uma lista de ações, consumidas em ordem;
    lista vazia responde 200. Uma ação é um status HTTP, uma exceção ou um
    callable (que pode prender a chamada).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls: list[tuple[str, str]] = []
        self.scripts: dict[str, list[Any]] = {"ocr": [], "extract": []}

    def count(self, kind: str) -> int:
        with self._lock:
            return sum(1 for call_kind, _ in self.calls if call_kind == kind)

    def schemas(self) -> set[str]:
        with self._lock:
            return {schema for _, schema in self.calls}

    def request(self, method: str, url: str, **kwargs: Any) -> _Response:
        if url.endswith("/api/v1/process"):
            kind = "ocr"
        elif url.endswith("/api/v1/extract"):
            kind = "extract"
        else:
            raise AssertionError(f"chamada externa não prevista: {method} {url}")
        schema = connection.schema_name
        with self._lock:
            self.calls.append((kind, schema))
            script = self.scripts[kind]
            action = script.pop(0) if script else 200
        if callable(action):
            action = action()
        if isinstance(action, Exception):
            raise action
        if kind == "ocr":
            body = {
                "raw_text": f"boleto do schema {schema}",
                "document_type": "boleto",
                "engine_used": "fake",
            }
        else:
            body = {
                "fields": {"valor": {"value": "10,00", "confidence": 0.9}},
                "confidence": 0.9,
            }
        return _Response(action, body)


class _PipelineCase(TransactionTestCase):
    slug = "jq-e2e"

    def setUp(self) -> None:
        storage_dir = tempfile.TemporaryDirectory()
        self.addCleanup(storage_dir.cleanup)
        env = mock.patch.dict(
            os.environ,
            {
                "DOCUPARSE_STORAGE_BACKEND": "local",
                "DOCUPARSE_LOCAL_STORAGE_DIR": storage_dir.name,
            },
        )
        env.start()
        self.addCleanup(env.stop)
        overrides = self.settings(
            DOCUPARSE_LOCAL_STORAGE_DIR=storage_dir.name,
            DOCUPARSE_AUTO_PROCESS_OCR=True,
            DOCUPARSE_AUTO_PROCESS_EXTRACTION=True,
            DOCUPARSE_INTERNAL_SERVICE_TOKEN=SERVICE_TOKEN,
        )
        overrides.enable()
        self.addCleanup(overrides.disable)

        self.services = FakeServices()
        http = mock.patch.object(
            service_errors.requests, "request", self.services.request
        )
        http.start()
        self.addCleanup(http.stop)

        self.tenant = self._make_tenant(self.slug)
        self.drain_worker = Worker(alive_file=None, reaper_interval=None, rng=_MidRng())

    # --- tenants e documentos ---------------------------------------------

    def _make_tenant(self, slug: str) -> Tenant:
        tenant = Tenant.objects.create(slug=slug, name=slug)

        def drop() -> None:
            connection.set_schema_to_public()
            tenant.delete(force_drop=True)

        self.addCleanup(drop)

        def seed() -> None:
            # O catálogo é global: o segundo tenant reaproveita o schema.
            schema, _ = SchemaConfig.objects.get_or_create(
                schema_id=SCHEMA_ID,
                version="v1",
                defaults={"definition": {"fields": ["valor"]}},
            )
            LayoutConfig.objects.get_or_create(
                layout=LAYOUT, defaults={"document_type": "", "schema_config": schema}
            )

        self._in(tenant, seed)
        return tenant

    def _in(self, tenant: Tenant, fn: Callable[[], Any]) -> Any:
        connection.set_tenant(tenant)
        try:
            return fn()
        finally:
            connection.set_schema_to_public()

    def _document(self, tenant: Tenant, document_id: UUID | None = None) -> Document:
        document_id = document_id or uuid4()
        stored = get_storage().put_bytes(
            document_original_key(tenant.slug, str(document_id)), b"%PDF e2e"
        )
        return self._in(
            tenant,
            lambda: Document.objects.create(
                id=document_id,
                channel="manual",
                file_uri=stored.uri,
                original_filename=f"{document_id}.pdf",
                layout=LAYOUT,
            ),
        )

    def _reload(self, tenant: Tenant, document_id: UUID) -> Document:
        return self._in(tenant, lambda: Document.objects.get(id=document_id))

    def _enqueue_ocr(self, tenant: Tenant, document: Document) -> ProcessingJob:
        job, created = enqueue(document, Step.OCR, tenant_schema=tenant.schema_name)
        assert created
        return job

    def _job(self, tenant: Tenant, document_id: UUID, step: str) -> ProcessingJob:
        return ProcessingJob.objects.get(
            tenant_schema=tenant.schema_name, document_id=document_id, step=step
        )

    # --- workers ----------------------------------------------------------

    def _drain(self, limit: int = 10) -> list:
        """Roda, sem threads, os jobs prontos (com `run_after` vencido)."""
        outcomes = []
        for _ in range(limit):
            job = self.drain_worker.claim_next(DRAIN_WORKER)
            if job is None:
                return outcomes
            outcomes.append(self.drain_worker.run_job(job, DRAIN_WORKER))
        raise AssertionError(f"a fila não esvaziou em {limit} jobs")

    def _in_thread(self, fn: Callable[[], Any], results: dict, key: str):
        def target() -> None:
            try:
                results[key] = fn()
            except Exception as exc:  # noqa: BLE001 - o teste confere o tipo
                results[key] = exc
            finally:
                connection.close()

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        return thread

    def _start_worker(self, **kwargs: Any) -> tuple[Worker, threading.Thread]:
        """`Worker` real numa thread, com lease curto para o reaper agir logo."""
        stop = threading.Event()
        options = {
            "concurrency": 1,
            "poll_interval": 0.05,
            "shutdown_grace": 5,
            "heartbeat_interval": 0.2,
            "alive_file": None,
            "stop_event": stop,
            "lease_seconds": 1,
            "reaper_interval": 0.2,
            "rng": _ZeroRng(),
        }
        options.update(kwargs)
        worker = Worker(**options)
        thread = threading.Thread(target=worker.run, daemon=True)
        thread.start()

        def stop_worker() -> None:
            stop.set()
            thread.join(15)

        self.addCleanup(stop_worker)
        return worker, thread

    @staticmethod
    def _stop(worker: Worker, thread: threading.Thread) -> None:
        worker.stop()
        thread.join(15)
        assert not thread.is_alive(), "o worker não parou"

    @staticmethod
    def _wait_until(condition: Callable[[], bool], timeout: float = 15) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.05)
        raise AssertionError(f"condição não atingida em {timeout} s")


class TestRestartMidJob(_PipelineCase):
    """1. O worker A morre no meio do OCR; o reaper do B devolve o job e o B
    conclui. Uma chamada paga por tentativa e nenhuma depois do sucesso."""

    def test_reaper_recovers_the_job_and_another_worker_finishes_it(self) -> None:
        document = self._document(self.tenant)
        job = self._enqueue_ocr(self.tenant, document)
        gate = _Gate(then=requests.ConnectionError("o pod do worker A morreu"))
        self.services.scripts["ocr"] = [gate]

        worker_a = Worker(alive_file=None, reaper_interval=None, rng=_ZeroRng())
        claimed = worker_a.claim_next(DEAD_WORKER)
        assert claimed is not None and claimed.id == job.id
        results: dict = {}
        zombie = self._in_thread(
            lambda: worker_a.run_job(claimed, DEAD_WORKER), results, "a"
        )
        assert gate.entered.wait(10), "o worker A não chegou ao OCR"

        worker_b, thread_b = self._start_worker()
        self._wait_until(
            lambda: (
                self._reload(self.tenant, document.id).status
                == DocStatus.VALIDATION_PENDING
            )
        )
        self._stop(worker_b, thread_b)
        job.refresh_from_db()
        assert self._run_status(job) == OrchestrationRun.Status.COMPLETED

        # A "volta" depois de tudo concluído: a guarda `locked_by` descarta.
        gate.release.set()
        zombie.join(15)
        assert results["a"].status == Status.QUEUED  # o que A queria gravar

        job.refresh_from_db()
        assert job.status == Status.DONE
        assert job.attempts == 2
        assert job.locked_by.startswith(worker_b.identity)
        extraction = self._job(self.tenant, document.id, Step.EXTRACTION)
        assert extraction.status == Status.DONE
        assert extraction.orchestration_run_id == job.orchestration_run_id

        assert self.services.count("ocr") == 2  # uma por tentativa
        assert self.services.count("extract") == 1
        assert not ProcessingJob.objects.filter(
            status__in=[Status.QUEUED, Status.RUNNING]
        ).exists()

        reloaded = self._reload(self.tenant, document.id)
        assert reloaded.status == DocStatus.VALIDATION_PENDING
        assert reloaded.raw_text_uri
        assert self._run_status(job) == OrchestrationRun.Status.COMPLETED

    def _run_status(self, job: ProcessingJob) -> str:
        return self._in(
            self.tenant,
            lambda: (
                OrchestrationRun.objects.get(run_id=job.orchestration_run_id).status
            ),
        )


class TestDoubleSubmission(_PipelineCase):
    """2. O mesmo evento duas vezes em paralelo → 1 documento e 1 job; o mesmo
    arquivo com outro nome → duplicado."""

    hold_seconds = 0.5

    def _post(self, payload: dict):
        client = APIClient()
        return client.post(
            reverse("document-received-event"),
            payload,
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {SERVICE_TOKEN}",
            HTTP_X_TENANT=self.slug,
        )

    def test_the_same_event_twice_in_parallel_creates_one_document_and_one_job(
        self,
    ) -> None:
        payload = _payload(self.slug, filename="nota.pdf", sha256=SHA)
        first_inside = threading.Event()
        original = event_consumers._reject_duplicate
        calls = {"n": 0}
        calls_lock = threading.Lock()

        def slow_first(sha256: str, filename: str) -> None:
            # O primeiro envio segura a transação aberta (com o evento já
            # inserido) enquanto o segundo chega: a corrida acontece sempre.
            original(sha256, filename)
            with calls_lock:
                calls["n"] += 1
                first = calls["n"] == 1
            if first:
                first_inside.set()
                time.sleep(self.hold_seconds)

        results: dict = {}
        with mock.patch.object(event_consumers, "_reject_duplicate", slow_first):
            first = self._in_thread(lambda: self._post(payload), results, "first")
            assert first_inside.wait(10)
            second = self._in_thread(lambda: self._post(payload), results, "second")
            first.join(15)
            second.join(15)

        statuses = sorted(
            getattr(results[key], "status_code", repr(results[key]))
            for key in ("first", "second")
        )
        assert statuses == [201, 201], statuses
        assert results["first"].json()["id"] == results["second"].json()["id"]
        assert self._in(self.tenant, Document.objects.count) == 1
        assert ProcessingJob.objects.filter(step=Step.OCR).count() == 1

    def test_the_same_file_with_another_name_is_a_duplicate(self) -> None:
        accepted = self._post(_payload(self.slug, filename="nota.pdf", sha256=SHA))
        rejected = self._post(_payload(self.slug, filename="copia.pdf", sha256=SHA))

        assert accepted.status_code == 201, accepted.content
        assert rejected.status_code == 409, rejected.content
        assert "nota.pdf" in rejected.json()["detail"]
        assert self._in(self.tenant, Document.objects.count) == 1
        assert ProcessingJob.objects.filter(step=Step.OCR).count() == 1


class _Clock:
    """`timezone.now` congelado, avançado pelo teste."""

    def __init__(self) -> None:
        self.now = timezone.now()

    def __call__(self):
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class TestPermanentVersusTransient(_PipelineCase):
    """3. 400 é permanente; 503 é transitório, com o backoff de 30 s e 2 min
    respeitado no relógio congelado; 503 cinco vezes esgota as tentativas.
    6. Depois do `failed`, o retry do dashboard cria um job novo, e o retry
    duplicado responde 409."""

    def setUp(self) -> None:
        super().setUp()
        self.clock = _Clock()
        frozen = mock.patch.object(timezone, "now", self.clock)
        frozen.start()
        self.addCleanup(frozen.stop)
        self.document = self._document(self.tenant)
        self.job = self._enqueue_ocr(self.tenant, self.document)

    def _run_once(self):
        claimed = self.drain_worker.claim_next(DRAIN_WORKER)
        assert claimed is not None, "nenhum job pronto"
        return self.drain_worker.run_job(claimed, DRAIN_WORKER)

    def _ready(self) -> bool:
        claimed = self.drain_worker.claim_next(DRAIN_WORKER)
        if claimed is None:
            return False
        # Devolve o claim de sondagem, sem gastar a tentativa.
        ProcessingJob.objects.filter(id=claimed.id).update(
            status=Status.QUEUED,
            attempts=claimed.attempts - 1,
            locked_by="",
            locked_at=None,
            heartbeat_at=None,
        )
        return True

    def test_400_is_permanent(self) -> None:
        self.services.scripts["ocr"] = [400]

        outcome = self._run_once()

        assert outcome.status == Status.FAILED
        self.job.refresh_from_db()
        assert self.job.status == Status.FAILED
        assert self.job.attempts == 1
        assert self.job.last_error_type == "PermanentServiceError"
        assert self.services.count("ocr") == 1
        reloaded = self._reload(self.tenant, self.document.id)
        assert reloaded.status == DocStatus.OCR_FAILED
        assert reloaded.metadata["processing_error"]["job_id"] == self.job.id
        self.clock.advance(3600)
        assert self._drain() == []

    def test_422_scanned_pdf_too_big_fails_on_the_first_attempt(self) -> None:
        # AR-37: o backend-ocr recusa PDF escaneado acima de OCR_MAX_SCANNED_PAGES
        # com 422, sem renderizar. Não pode virar poison pill.
        self.services.scripts["ocr"] = [422]

        assert self._run_once().status == Status.FAILED
        self.job.refresh_from_db()
        assert self.job.attempts == 1
        assert self.job.last_error_type == "PermanentServiceError"
        assert "HTTP 422" in self.job.last_error_message
        assert self.services.count("ocr") == 1
        reloaded = self._reload(self.tenant, self.document.id)
        assert reloaded.status == DocStatus.OCR_FAILED
        self.clock.advance(3600)
        assert self._drain() == []

    def test_503_twice_then_200_waits_for_the_backoff(self) -> None:
        self.services.scripts["ocr"] = [503, 503, 200]
        start = self.clock.now

        assert self._run_once().status == Status.QUEUED
        self.job.refresh_from_db()
        assert self.job.run_after == start + timedelta(seconds=30)
        assert self.job.last_error_type == "TransientServiceError"
        self.clock.advance(29)
        assert not self._ready()
        self.clock.advance(1)

        assert self._run_once().status == Status.QUEUED
        self.job.refresh_from_db()
        assert self.job.run_after == start + timedelta(seconds=30 + 120)
        self.clock.advance(119)
        assert not self._ready()
        self.clock.advance(1)

        assert self._run_once().status == Status.DONE
        self.job.refresh_from_db()
        assert self.job.status == Status.DONE
        assert self.job.attempts == 3
        assert self.services.count("ocr") == 3

        self._drain()  # a extração encadeada
        assert self.services.count("extract") == 1
        assert (
            self._reload(self.tenant, self.document.id).status
            == DocStatus.VALIDATION_PENDING
        )

    def _exhaust_with_503(self) -> None:
        self.services.scripts["ocr"] = [503] * 5
        for _ in range(5):
            self._run_once()
            self.clock.advance(1800)

    def test_503_five_times_exhausts_the_attempts(self) -> None:
        self._exhaust_with_503()

        self.job.refresh_from_db()
        assert self.job.status == Status.FAILED
        assert self.job.attempts == self.job.max_attempts == 5
        assert self.services.count("ocr") == 5
        assert self._drain() == []
        assert self.services.count("ocr") == 5
        assert (
            self._reload(self.tenant, self.document.id).status == DocStatus.OCR_FAILED
        )

    # --- 6. retry manual --------------------------------------------------

    def _operator_client(self) -> APIClient:
        permission, _ = Permission.objects.get_or_create(
            code="operations.access", defaults={"description": "Ops"}
        )
        role, _ = Role.objects.get_or_create(name="e2e-ops")
        role.permissions.set([permission])
        user = get_user_model().objects.create_user(
            username=f"ops@{self.slug}.test", password="pw"
        )
        UserProfile.objects.create(user=user, tenant=self.tenant, role_ref=role)
        token = RefreshToken.for_user(user)
        token["tenant"] = self.tenant.slug
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
        return client

    def test_manual_retry_after_failed_creates_a_new_job_and_a_second_is_409(
        self,
    ) -> None:
        self._exhaust_with_503()
        client = self._operator_client()
        url = reverse("document-retry-step", args=[self.document.id, "ocr"])

        accepted = client.post(url)
        duplicate = client.post(url)

        assert accepted.status_code == 202, accepted.content
        retry_job = ProcessingJob.objects.get(id=accepted.json()["job_id"])
        assert retry_job.id != self.job.id
        assert retry_job.status == Status.QUEUED
        assert retry_job.attempts == 0
        assert retry_job.payload["run_name"] == "retry_ocr"
        assert duplicate.status_code == 409, duplicate.content
        assert duplicate.json()["job_id"] == retry_job.id

        self._drain()  # OCR 200 e a extração encadeada
        retry_job.refresh_from_db()
        assert retry_job.status == Status.DONE
        assert retry_job.attempts == 1
        assert (
            self._reload(self.tenant, self.document.id).status
            == DocStatus.VALIDATION_PENDING
        )


class TestErpDispatchNeverResends(_PipelineCase):
    """4. Heartbeat perdido no `erp_dispatch` → ERP_FAILED, sem reenvio."""

    def setUp(self) -> None:
        super().setUp()
        events_dir = tempfile.TemporaryDirectory()
        self.addCleanup(events_dir.cleanup)
        env = mock.patch.dict(
            os.environ,
            {
                SANDBOX_HOSTS_ENV: SANDBOX_HOST,
                "DOCUPARSE_LOCAL_EVENT_DIR": events_dir.name,
            },
        )
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(LIVE_WRITES_ENV, None)
        events = self.settings(DOCUPARSE_LOCAL_EVENT_DIR=events_dir.name)
        events.enable()
        self.addCleanup(events.disable)

        self.gate = _Gate(then=requests.ConnectionError("o pod do worker A morreu"))
        self.read_session = FakeSession(
            {
                ("GET", "fornecedores"): [
                    {
                        erp_payload.SUPPLIER_ID_KEY: "321",
                        erp_payload.SUPPLIER_TAX_ID_KEYS[0]: SUPPLIER_CNPJ,
                    }
                ],
                ("GET", "despesas"): [],
            }
        )
        self.write_session = FakeSession({("POST", "despesas"): self.gate})
        for target, factory in (
            (
                "erp_export.connector.SuperlogicaClient",
                lambda app, acc, url: reader(self.read_session),
            ),
            (
                "erp_export.connector.SuperlogicaWriter",
                lambda app, acc, url: SuperlogicaWriter(
                    app, acc, url, session=self.write_session
                ),
            ),
        ):
            patcher = mock.patch(target, factory)
            patcher.start()
            self.addCleanup(patcher.stop)

        def world() -> Document:
            config = make_settings(
                IntegrationSettings.SuperlogicaMode.SANDBOX,
                dry_run=False,
                base_url=SANDBOX_URL,
            )
            save_fake_tokens(config)
            # A despesa é do processo de pagamento: a nota a lança com o boleto.
            world = make_world()
            document = make_document(world, invoice_fields())
            confirm_payment(document, make_document(world, boleto_fields()))
            publish_erp_integration_requested(document)
            return document

        self.document = self._in(self.tenant, world)

    def test_lost_heartbeat_fails_the_send_without_resending(self) -> None:
        job = self._job(self.tenant, self.document.id, Step.ERP_DISPATCH)
        assert job.max_attempts == 1

        worker_a = Worker(alive_file=None, reaper_interval=None)
        claimed = worker_a.claim_next(DEAD_WORKER)
        assert claimed is not None and claimed.id == job.id
        results: dict = {}
        zombie = self._in_thread(
            lambda: worker_a.run_job(claimed, DEAD_WORKER), results, "a"
        )
        assert self.gate.entered.wait(10), "o worker A não chegou ao POST"

        worker_b, thread_b = self._start_worker()
        self._wait_until(
            lambda: ProcessingJob.objects.get(id=job.id).status == Status.FAILED
        )
        assert (
            self._reload(self.tenant, self.document.id).status == DocStatus.ERP_FAILED
        )
        # O B segue fazendo claims e passadas do reaper: nada volta à fila.
        time.sleep(1.0)
        self._stop(worker_b, thread_b)
        assert len(self.write_session.posts()) == 1

        self.gate.release.set()  # A volta sem resposta do ERP
        zombie.join(15)

        job.refresh_from_db()
        assert job.status == Status.FAILED
        assert job.attempts == 1
        assert job.last_error_type == HEARTBEAT_LOST
        assert len(self.write_session.posts()) == 1
        assert (
            ProcessingJob.objects.filter(
                document_id=self.document.id, step=Step.ERP_DISPATCH
            ).count()
            == 1
        )
        assert (
            self._reload(self.tenant, self.document.id).status == DocStatus.ERP_FAILED
        )


class TestTenantIsolation(_PipelineCase):
    """5. O job do tenant A nunca lê nem escreve no schema do B. Os dois
    documentos têm o mesmo UUID: o roteamento é por `tenant_schema`."""

    def _snapshot(self, tenant: Tenant, document_id: UUID) -> dict:
        def read() -> dict:
            document = Document.objects.get(id=document_id)
            return {
                "status": document.status,
                "raw_text_uri": document.raw_text_uri,
                "metadata": document.metadata,
                "runs": OrchestrationRun.objects.count(),
                "executions": TaskExecution.objects.count(),
            }

        return self._in(tenant, read)

    def _raw_text_exists(self, tenant: Tenant, document_id: UUID) -> bool:
        key = document_ocr_raw_text_key(tenant.slug, str(document_id))
        root = os.environ["DOCUPARSE_LOCAL_STORAGE_DIR"]
        return os.path.exists(os.path.join(root, key))

    def _process(self, tenant: Tenant, document: Document) -> None:
        self.services.calls.clear()
        self._enqueue_ocr(tenant, document)
        self._drain()
        # OCR e extração, os dois com o schema do próprio tenant ativo.
        assert [kind for kind, _ in self.services.calls] == ["ocr", "extract"]
        assert self.services.schemas() == {tenant.schema_name}

    def test_a_job_only_touches_its_own_tenant(self) -> None:
        tenant_b = self._make_tenant(f"{self.slug}-b")
        shared_id = uuid4()
        doc_a = self._document(self.tenant, shared_id)
        doc_b = self._document(tenant_b, shared_id)
        b_before = self._snapshot(tenant_b, shared_id)

        self._process(self.tenant, doc_a)

        a_after = self._snapshot(self.tenant, shared_id)
        assert a_after["status"] == DocStatus.VALIDATION_PENDING
        assert self.tenant.slug in a_after["raw_text_uri"]
        assert a_after["runs"] >= 1 and a_after["executions"] >= 2
        assert self._snapshot(tenant_b, shared_id) == b_before
        assert self._raw_text_exists(self.tenant, shared_id)
        assert not self._raw_text_exists(tenant_b, shared_id)

        self._process(tenant_b, doc_b)

        b_after = self._snapshot(tenant_b, shared_id)
        assert b_after["status"] == DocStatus.VALIDATION_PENDING
        assert tenant_b.slug in b_after["raw_text_uri"]
        assert b_after["raw_text_uri"] != a_after["raw_text_uri"]
        assert self._snapshot(self.tenant, shared_id) == a_after
        text_b = get_storage().get_bytes(b_after["raw_text_uri"]).decode()
        assert tenant_b.schema_name in text_b
        assert self.tenant.schema_name not in text_b.replace(tenant_b.schema_name, "")
