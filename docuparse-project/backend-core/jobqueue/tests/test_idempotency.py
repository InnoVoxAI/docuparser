"""Idempotência por (documento, etapa) e efeito no documento (AR-33).

- OCR com o texto no storage não chama o backend-ocr; `force` chama.
- Extração `completed` não chama o LLM; `force` chama.
- Documento com status mudado (antes ou durante a chamada paga) → `cancelled`,
  sem sobrescrever.
- Falha definitiva: `ocr` → OCR_FAILED, `extraction` → state `failed`,
  `erp_dispatch` → ERP_FAILED.

`TestCase` com tenant real (o mesmo `_TenantJobTestCase` do test_worker). O
storage é um dicionário em memória: o `.env` local aponta para o S3.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.test import override_settings
from documents.models import Document, ERPIntegrationAttempt, ExtractionResult
from documents.services.service_errors import (
    PermanentServiceError,
    TransientServiceError,
)
from events import ERPIntegrationRequestedEvent

from jobqueue.models import ProcessingJob
from jobqueue.tests.test_worker import (
    ERP_CONSUMER,
    EXTRACT_BODY,
    OCR_BODY,
    _TenantJobTestCase,
)

Step = ProcessingJob.Step
Status = ProcessingJob.Status
DocStatus = Document.Status

OCR_CLIENT = "documents.services.ocr_processor.OCRClient"
LANGEXTRACT_CLIENT = "documents.services.ocr_processor.LangExtractClient"
RESOLVE_SCHEMA = "documents.services.ocr_processor._resolve_schema_for_extraction"
RAW_TEXT_URI = "mem://raw/doc.json"


class _MemStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.exists_calls = 0

    def get_bytes(self, uri: str) -> bytes:
        return self.objects[uri]

    def put_bytes(self, key: str, data: bytes) -> SimpleNamespace:
        uri = f"mem://{key}"
        self.objects[uri] = data
        return SimpleNamespace(uri=uri)

    def exists(self, uri: str) -> bool:
        self.exists_calls += 1
        return uri in self.objects


def _ocr_result() -> dict:
    return {"raw_text": "texto novo", "document_type": "nota_fiscal"}


class _IdempotencyTestCase(_TenantJobTestCase):
    slug = "jq-idem"

    def setUp(self) -> None:
        super().setUp()
        self.storage = _MemStorage()
        self.storage.objects[self.document.file_uri] = b"%PDF-1.4 fixture"
        for target in (
            "documents.services.ocr_processor.get_storage",
            "docuparse_storage.get_storage",
        ):
            patcher = mock.patch(target, return_value=self.storage)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _update(self, **fields) -> None:
        self._in_tenant(
            lambda: Document.objects.filter(id=self.document.id).update(**fields)
        )

    def _reload(self) -> Document:
        return self._in_tenant(lambda: Document.objects.get(id=self.document.id))

    def _store_raw_text(self, text: str = "texto antigo") -> None:
        self.storage.objects[RAW_TEXT_URI] = json.dumps({"raw_text": text}).encode()
        self._update(raw_text_uri=RAW_TEXT_URI)

    def _job(self, job_id: int) -> ProcessingJob:
        return ProcessingJob.objects.get(id=job_id)


class OcrIdempotencyTests(_IdempotencyTestCase):
    def test_repeated_ocr_after_success_does_not_call_backend_ocr(self) -> None:
        self._store_raw_text()
        self._enqueue()
        with mock.patch(OCR_CLIENT) as client:
            job, outcome = self._claim_and_run()

        assert client.call_count == 0
        assert outcome.status == Status.DONE
        assert self.storage.exists_calls == 1
        assert self._reload().status == DocStatus.OCR_COMPLETED
        # Encadeia a extração, sem `force`.
        extraction = ProcessingJob.objects.get(step=Step.EXTRACTION)
        assert extraction.status == Status.QUEUED
        assert extraction.payload == {}

    def test_skip_keeps_an_advanced_status(self) -> None:
        self._store_raw_text()
        self._update(status=DocStatus.VALIDATION_PENDING)
        self._enqueue()
        with mock.patch(OCR_CLIENT) as client:
            _, outcome = self._claim_and_run()

        assert client.call_count == 0
        assert outcome.status == Status.DONE
        assert self._reload().status == DocStatus.VALIDATION_PENDING

    def test_skip_moves_ocr_failed_to_ocr_completed(self) -> None:
        self._store_raw_text()
        self._update(status=DocStatus.OCR_FAILED)
        self._enqueue()
        with mock.patch(OCR_CLIENT) as client:
            self._claim_and_run()

        assert client.call_count == 0
        assert self._reload().status == DocStatus.OCR_COMPLETED

    def test_force_calls_backend_ocr_and_forces_the_chained_extraction(self) -> None:
        self._store_raw_text()
        self._enqueue(payload={"force": True, "run_name": "retry_ocr"})
        with mock.patch(OCR_CLIENT) as client:
            client.return_value.process_document.return_value = _ocr_result()
            _, outcome = self._claim_and_run()

        assert client.return_value.process_document.call_count == 1
        assert outcome.status == Status.DONE
        assert self.storage.exists_calls == 0
        document = self._reload()
        assert document.status == DocStatus.OCR_COMPLETED
        stored = json.loads(self.storage.get_bytes(document.raw_text_uri))
        assert stored["raw_text"] == "texto novo"
        extraction = ProcessingJob.objects.get(step=Step.EXTRACTION)
        assert extraction.payload == {"run_name": "retry_ocr", "force": True}

    def test_missing_object_in_storage_calls_backend_ocr(self) -> None:
        self._update(raw_text_uri="mem://raw/sumiu.json")
        self._enqueue()
        with mock.patch(OCR_CLIENT) as client:
            client.return_value.process_document.return_value = _ocr_result()
            _, outcome = self._claim_and_run()

        assert client.return_value.process_document.call_count == 1
        assert outcome.status == Status.DONE

    def test_storage_error_counts_as_missing(self) -> None:
        self._store_raw_text()
        self._enqueue()
        with (
            mock.patch.object(self.storage, "exists", side_effect=OSError("s3 down")),
            mock.patch(OCR_BODY, return_value=self.document) as ocr,
        ):
            _, outcome = self._claim_and_run()

        assert ocr.call_count == 1
        assert outcome.status == Status.DONE

    def test_empty_raw_text_uri_calls_backend_ocr(self) -> None:
        self._enqueue()
        with mock.patch(OCR_BODY, return_value=self.document) as ocr:
            self._claim_and_run()
        assert ocr.call_count == 1
        assert self.storage.exists_calls == 0


class ExtractionIdempotencyTests(_IdempotencyTestCase):
    def setUp(self) -> None:
        super().setUp()
        self._update(
            status=DocStatus.VALIDATION_PENDING,
            metadata={"extraction": {"state": "completed", "schema_id": "s1"}},
        )

    def test_completed_extraction_does_not_call_the_llm(self) -> None:
        self._enqueue(Step.EXTRACTION)
        with mock.patch(EXTRACT_BODY) as extract:
            job, outcome = self._claim_and_run()

        assert extract.call_count == 0
        assert outcome.status == Status.DONE
        assert self._job(job.id).status == Status.DONE

    def test_force_runs_the_extraction_again(self) -> None:
        self._enqueue(Step.EXTRACTION, payload={"force": True})
        with mock.patch(EXTRACT_BODY) as extract:
            _, outcome = self._claim_and_run()

        assert extract.call_count == 1
        assert outcome.status == Status.DONE

    def test_failed_extraction_runs_again(self) -> None:
        self._update(metadata={"extraction": {"state": "failed"}})
        self._enqueue(Step.EXTRACTION)
        with mock.patch(EXTRACT_BODY) as extract:
            self._claim_and_run()
        assert extract.call_count == 1


class StatusChangedTests(_IdempotencyTestCase):
    def _assert_cancelled(self, job_id: int) -> ProcessingJob:
        row = self._job(job_id)
        assert row.status == Status.CANCELLED
        assert row.finished_at is not None
        assert row.last_error_type == "DocumentStatusChanged"
        assert "APPROVED" in row.last_error_message
        return row

    def test_approved_document_cancels_ocr_without_calling_backend(self) -> None:
        self._update(status=DocStatus.APPROVED)
        self._enqueue(payload={"force": True})
        with mock.patch(OCR_CLIENT) as client:
            job, outcome = self._claim_and_run()

        assert client.call_count == 0
        assert outcome.status == Status.CANCELLED
        self._assert_cancelled(job.id)
        assert not ProcessingJob.objects.filter(step=Step.EXTRACTION).exists()
        assert self._reload().status == DocStatus.APPROVED

    def test_approval_during_ocr_is_not_overwritten(self) -> None:
        def approve_mid_call(*args, **kwargs):
            # Dentro do job o schema já é o do tenant.
            Document.objects.filter(id=self.document.id).update(
                status=DocStatus.APPROVED
            )
            return _ocr_result()

        self._enqueue()
        with mock.patch(OCR_CLIENT) as client:
            client.return_value.process_document.side_effect = approve_mid_call
            job, outcome = self._claim_and_run()

        assert outcome.status == Status.CANCELLED
        self._assert_cancelled(job.id)
        document = self._reload()
        assert document.status == DocStatus.APPROVED
        assert document.raw_text_uri == ""
        assert not ProcessingJob.objects.filter(step=Step.EXTRACTION).exists()

    def test_rejected_document_cancels_extraction(self) -> None:
        self._update(status=DocStatus.REJECTED)
        self._enqueue(Step.EXTRACTION, payload={"force": True})
        with mock.patch(EXTRACT_BODY) as extract:
            job, outcome = self._claim_and_run()

        assert extract.call_count == 0
        row = self._job(job.id)
        assert row.status == Status.CANCELLED
        assert "REJECTED" in row.last_error_message

    @override_settings(DOCUPARSE_AUTO_PROCESS_EXTRACTION=True)
    def test_approval_during_extraction_is_not_overwritten(self) -> None:
        self._store_raw_text()
        self._update(status=DocStatus.OCR_COMPLETED)
        self._in_tenant(
            lambda: ExtractionResult.objects.create(
                document_id=self.document.id,
                schema_id="s1",
                schema_version=1,
                fields={"valor": "aprovado"},
                confidence=0.9,
            )
        )

        def approve_mid_call(**kwargs):
            Document.objects.filter(id=self.document.id).update(
                status=DocStatus.APPROVED
            )
            return {"fields": {"valor": "do LLM"}, "confidence": 0.5}

        schema = SimpleNamespace(schema_id="s1", version=1, definition={})
        self._enqueue(Step.EXTRACTION)
        with (
            mock.patch(RESOLVE_SCHEMA, return_value=schema),
            mock.patch(LANGEXTRACT_CLIENT) as client,
        ):
            client.return_value.extract_with_schema.side_effect = approve_mid_call
            job, outcome = self._claim_and_run()

        assert client.return_value.extract_with_schema.call_count == 1
        assert outcome.status == Status.CANCELLED
        self._assert_cancelled(job.id)
        document = self._reload()
        assert document.status == DocStatus.APPROVED
        assert document.metadata["extraction"]["state"] == "cancelled"
        result = self._in_tenant(
            lambda: ExtractionResult.objects.get(document_id=self.document.id)
        )
        assert result.fields == {"valor": "aprovado"}


class FailureEffectTests(_IdempotencyTestCase):
    def test_permanent_ocr_error_moves_document_to_ocr_failed(self) -> None:
        self._enqueue()
        with mock.patch(
            OCR_BODY,
            side_effect=PermanentServiceError("backend-ocr", "x", status_code=400),
        ):
            job, outcome = self._claim_and_run()

        assert outcome.status == Status.FAILED
        document = self._reload()
        assert document.status == DocStatus.OCR_FAILED
        error = document.metadata["processing_error"]
        assert error["error_type"] == "PermanentServiceError"
        assert error["job_id"] == job.id
        assert error["attempts"] == 1

    def test_exhausted_transient_ocr_error_moves_document_to_ocr_failed(self) -> None:
        queued = self._enqueue()
        ProcessingJob.objects.filter(id=queued.id).update(attempts=4)
        with mock.patch(
            OCR_BODY,
            side_effect=TransientServiceError("backend-ocr", "x", status_code=503),
        ):
            _, outcome = self._claim_and_run()

        assert outcome.status == Status.FAILED
        document = self._reload()
        assert document.status == DocStatus.OCR_FAILED
        assert document.metadata["processing_error"]["attempts"] == 5

    def test_transient_error_with_attempts_left_leaves_document_alone(self) -> None:
        self._enqueue()
        with mock.patch(
            OCR_BODY,
            side_effect=TransientServiceError("backend-ocr", "x", status_code=503),
        ):
            _, outcome = self._claim_and_run()

        assert outcome.status == Status.QUEUED
        document = self._reload()
        assert document.status == DocStatus.RECEIVED
        assert "processing_error" not in (document.metadata or {})

    def test_ocr_failure_on_an_advanced_document_only_records_the_error(self) -> None:
        self._update(status=DocStatus.VALIDATION_PENDING)
        self._enqueue(payload={"force": True})
        with mock.patch(
            OCR_BODY,
            side_effect=PermanentServiceError("backend-ocr", "x", status_code=400),
        ):
            self._claim_and_run()

        document = self._reload()
        assert document.status == DocStatus.VALIDATION_PENDING
        assert document.metadata["processing_error"]["error_type"] == (
            "PermanentServiceError"
        )

    def test_lost_lock_applies_no_effect(self) -> None:
        self._enqueue()
        job = self.worker.claim_next(self.locked_by)
        ProcessingJob.objects.filter(id=job.id).update(
            status=Status.QUEUED, locked_by=""
        )
        with mock.patch(
            OCR_BODY,
            side_effect=PermanentServiceError("backend-ocr", "x", status_code=400),
        ):
            self.worker.run_job(job, self.locked_by)

        assert self._reload().status == DocStatus.RECEIVED

    def test_extraction_failure_marks_state_failed_and_keeps_status(self) -> None:
        self._update(
            status=DocStatus.OCR_COMPLETED,
            metadata={"extraction": {"state": "running", "schema_id": "s1"}},
        )
        self._enqueue(Step.EXTRACTION)
        with mock.patch(
            EXTRACT_BODY,
            side_effect=PermanentServiceError("langextract", "x", status_code=422),
        ):
            job, outcome = self._claim_and_run()

        assert outcome.status == Status.FAILED
        document = self._reload()
        assert document.status == DocStatus.OCR_COMPLETED
        extraction = document.metadata["extraction"]
        assert extraction["state"] == "failed"
        assert extraction["error_type"] == "PermanentServiceError"
        assert extraction["job_id"] == job.id
        assert extraction["schema_id"] == "s1"


class ErpFailureEffectTests(_IdempotencyTestCase):
    def _event(self) -> dict:
        return ERPIntegrationRequestedEvent(
            tenant_id=self.tenant.slug,
            document_id=self.document.id,
            source="test",
            data={
                "connector": "superlogica",
                "payload": {},
                "idempotency_key": f"key-{uuid4()}",
            },
        ).model_dump(mode="json")

    def test_unexpected_erp_error_moves_document_to_erp_failed(self) -> None:
        self._update(status=DocStatus.ERP_INTEGRATION_REQUESTED)
        event = self._event()
        self._enqueue(Step.ERP_DISPATCH, payload=event)
        with (
            mock.patch(ERP_CONSUMER, side_effect=RuntimeError("db hiccup")),
            mock.patch("erp_export.outcome.event_bus_from_env"),
        ):
            job, outcome = self._claim_and_run()

        assert outcome.status == Status.FAILED
        assert self._reload().status == DocStatus.ERP_FAILED
        attempt = self._in_tenant(
            lambda: ERPIntegrationAttempt.objects.get(
                idempotency_key=event["data"]["idempotency_key"]
            )
        )
        assert attempt.status == ERPIntegrationAttempt.Status.FAILED
        assert attempt.response_payload["retryable"] is True
        assert attempt.response_payload["outcome_unknown"] is True

    def test_document_already_sent_is_not_overwritten(self) -> None:
        self._update(status=DocStatus.ERP_SENT)
        self._enqueue(Step.ERP_DISPATCH, payload=self._event())
        with mock.patch(ERP_CONSUMER, side_effect=RuntimeError("boom")):
            _, outcome = self._claim_and_run()

        assert outcome.status == Status.FAILED
        assert self._reload().status == DocStatus.ERP_SENT
