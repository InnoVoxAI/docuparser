from __future__ import annotations

import json
import logging
import time
from io import BytesIO

from accounting.services import run_classification_safely
from catalog.models import LayoutConfig, SchemaConfig
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from docuparse_orchestrator.decorators import task
from docuparse_storage import document_ocr_raw_text_key, get_storage
from models.classifier import classify

from documents.models import Document, DocumentStatusChanged, ExtractionResult
from documents.services.auto_approval import (
    auto_approve_document_safely,
    auto_confirm_payments_safely,
)
from documents.services.langextract_client import (
    LangExtractClient,
    extraction_metadata,
)
from documents.services.ocr_client import OCRClient
from documents.services.payment_matching import run_payment_matching_safely
from documents.services.service_errors import TransientServiceError

logger = logging.getLogger(__name__)


def _log_step(step: str, document_id, tenant_slug: str, schema: str, **fields) -> None:
    """Marca uma etapa do pipeline de OCR.

    A última etapa logada antes de um `jobqueue_step_error` ou de um job que
    falhou diz qual dependência caiu (storage de leitura, backend-ocr, storage de escrita). Os
    valores saem com ``repr()`` porque é o que expõe aspas/espaços vindos de env.
    """
    detail = " | ".join(f"{key}={value!r}" for key, value in fields.items())
    logger.info(
        "ocr_processor: step=%s | document_id=%s | tenant=%s | schema=%s | %s",
        step,
        document_id,
        tenant_slug,
        schema,
        detail,
    )


# Status em que a fila (AR-33) aceita gravar o resultado de cada etapa. Fora
# deles (aprovado, rejeitado, ERP_*), alguém mexeu no documento no meio do
# caminho e o job termina `cancelled`, sem sobrescrever.
OCR_JOB_EXPECTED_FROM = (
    Document.Status.RECEIVED,
    Document.Status.OCR_FAILED,
    Document.Status.OCR_COMPLETED,
    Document.Status.VALIDATION_PENDING,
)
EXTRACTION_JOB_EXPECTED_FROM = (
    Document.Status.OCR_COMPLETED,
    Document.Status.VALIDATION_PENDING,
)


def process_document_ocr(
    document_id, tenant_slug: str | None = None, *, guard_from=None
) -> Document:
    """OCR do documento. Com `guard_from` (a fila, AR-33), a gravação final
    trava a linha e só acontece se o status ainda estiver nesse conjunto; senão
    levanta `DocumentStatusChanged` e não grava nada no documento."""
    from django.db import connection as _conn

    document = Document.objects.get(id=document_id)
    if not tenant_slug:
        # Fallback: derive from schema name when called directly (e.g. tests, management commands)
        schema_name = _conn.schema_name or "public"
        tenant_slug = (
            schema_name.removeprefix("tenant_") if schema_name != "public" else "public"
        )

    _log_step(
        "storage_read",
        document_id,
        tenant_slug,
        _conn.schema_name,
        file_uri=document.file_uri,
    )
    content = get_storage().get_bytes(document.file_uri)

    _log_step(
        "ocr_request",
        document_id,
        tenant_slug,
        _conn.schema_name,
        url=settings.BACKEND_OCR_URL,
        size_bytes=len(content),
    )
    result = OCRClient().process_document(
        BytesIO(content),
        document.original_filename or f"{document.id}.pdf",
        legacy_extraction=False,
    )

    raw_text = result.get("raw_text") or result.get("raw_text_fallback") or ""
    raw_text_formatted = result.get("raw_text_formatted", "")
    # AR-89: páginas que o OCR não conseguiu ler (429 esgotado, JSON ilegível),
    # que vieram truncadas ou com texto ruim (só rótulos, laço de repetição,
    # dígitos trocados por letras). O documento segue, mas o texto fica marcado.
    ocr_completeness = result.get("ocr_completeness")
    if isinstance(ocr_completeness, dict) and ocr_completeness.get("complete") is False:
        logger.warning(
            "ocr_processor: ocr_text_incomplete | document_id=%s | tenant=%s | "
            "pages_total=%s | pages_failed=%s | pages_truncated=%s | "
            "pages_low_quality=%s | text_quality_issues=%s",
            document_id,
            tenant_slug,
            ocr_completeness.get("pages_total"),
            ",".join(ocr_completeness.get("pages_failed") or []) or "-",
            ",".join(ocr_completeness.get("pages_truncated") or []) or "-",
            ",".join(ocr_completeness.get("pages_low_quality") or []) or "-",
            ",".join(ocr_completeness.get("text_quality_issues") or []) or "-",
        )

    _log_step(
        "storage_write",
        document_id,
        tenant_slug,
        _conn.schema_name,
        engine=result.get("engine_used", "unknown"),
        raw_text_chars=len(raw_text),
        formatted_chars=len(raw_text_formatted),
        formatted_preview=raw_text_formatted[:200],
    )

    raw_text_payload = {
        "raw_text": raw_text,
        "raw_text_formatted": raw_text_formatted,
        "document_type": result.get("document_type", "unknown"),
        "engine_used": result.get("engine_used", "unknown"),
        "ocr": {
            "engine_used": result.get("engine_used", "unknown"),
            "classification": result.get("document_type", "unknown"),
            "preprocessing_hint": result.get("preprocessing_hint", ""),
            "classification_engine_preprocessing_hints": result.get(
                "classification_engine_preprocessing_hints", {}
            ),
            # Só o OCR por imagem do OpenRouter mede; os outros engines não mandam.
            **(
                {"completeness": ocr_completeness}
                if isinstance(ocr_completeness, dict)
                else {}
            ),
        },
        "processed_at": timezone.now().isoformat(),
    }
    stored = get_storage().put_bytes(
        document_ocr_raw_text_key(tenant_slug, str(document.id)),
        json.dumps(raw_text_payload, ensure_ascii=False).encode("utf-8"),
    )

    with transaction.atomic():
        if guard_from is not None:
            document.lock_expecting(guard_from)
        document.raw_text_uri = stored.uri
        document.document_type = (
            result.get("document_type", "") or document.document_type
        )
        document.status = Document.Status.OCR_COMPLETED
        document.save(
            update_fields=["raw_text_uri", "document_type", "status", "updated_at"]
        )
    _log_step(
        "ocr_completed",
        document_id,
        tenant_slug,
        _conn.schema_name,
        raw_text_uri=stored.uri,
    )
    return document


def _ocr_task_body(
    document_id, tenant_slug: str | None = None, *, guard_from=None
) -> dict:
    document = process_document_ocr(
        document_id, tenant_slug=tenant_slug, guard_from=guard_from
    )
    # Uma referência (URI), não o texto bruto inteiro — evita inflar a linha
    # de TaskExecution com um blob potencialmente grande; quem quiser o texto
    # completo lê de storage por esse URI.
    return {
        "document_id": str(document.id),
        "document_type": document.document_type,
        "raw_text_uri": document.raw_text_uri,
    }


# Chaves que só descrevem uma falha: `error`/`error_type` (daqui e do sweeper)
# e `job_id`/`attempts` (falha definitiva do job, `record_extraction_failure`).
_EXTRACTION_FAILURE_KEYS = ("error", "error_type", "job_id", "attempts")


def _record_extraction(document: Document, state: str, **details) -> None:
    """Persist the extraction lifecycle into document.metadata['extraction'].

    Makes pipeline failures visible in the UI and queryable in the DB instead of being
    swallowed by a logger.warning. States: running | completed | failed | pending_no_schema.
    """
    meta = dict(document.metadata or {})
    extraction = dict(meta.get("extraction") or {})
    if state != "failed":
        # Nova tentativa (ou fim sem falha): o erro da tentativa anterior não
        # vale mais. Sem isso, `error` e o `job_id` do job que falhou ficavam
        # no metadata depois de um retry que deu certo (AR-97).
        for stale_key in _EXTRACTION_FAILURE_KEYS:
            extraction.pop(stale_key, None)
    extraction["state"] = state
    extraction["updated_at"] = timezone.now().isoformat()
    extraction["service_url"] = getattr(settings, "BACKEND_OCR_URL", "")
    for key, value in details.items():
        if value is not None:
            extraction[key] = value
    meta["extraction"] = extraction
    document.metadata = meta
    document.save(update_fields=["metadata", "updated_at"])


# Por que a extração automática terminou sem chamar o LLM (AR-90). Vai no
# payload do TaskExecution e do job (`outcome`), e o dashboard mostra a etapa
# como SKIPPED em vez de OK. `None` = houve extração.
EXTRACTION_SKIPPED_DISABLED = "skipped_disabled"
EXTRACTION_SKIPPED_NO_TEXT = "skipped_no_text"
EXTRACTION_SKIPPED_UNREADABLE_TEXT = "skipped_unreadable_text"
EXTRACTION_SKIPPED_NO_SCHEMA = "skipped_no_schema"


def auto_extract_after_ocr(document: Document, *, guard_from=None) -> str | None:
    """Extração automática depois do OCR.

    Com `guard_from` (a fila, AR-33), o resultado do LLM só é gravado se, sob
    trava, o status ainda estiver nesse conjunto. Se mudou (aprovação ou
    rejeição no meio), nada do resultado é gravado, a extração fica
    `cancelled` no metadata e `DocumentStatusChanged` sobe para o worker.

    Devolve um `EXTRACTION_SKIPPED_*` quando nada foi extraído, ou `None`.
    """
    if not settings.DOCUPARSE_AUTO_PROCESS_EXTRACTION:
        return EXTRACTION_SKIPPED_DISABLED
    if not document.raw_text_uri:
        return EXTRACTION_SKIPPED_NO_TEXT

    try:
        storage = get_storage()
        payload = json.loads(storage.get_bytes(document.raw_text_uri).decode("utf-8"))
        raw_text = str(payload.get("raw_text") or "")
    except Exception as exc:
        logger.warning(
            "auto_extract_failed_reading_text",
            extra={"document_id": str(document.id), "error": str(exc)},
        )
        return EXTRACTION_SKIPPED_UNREADABLE_TEXT

    if not raw_text.strip():
        return EXTRACTION_SKIPPED_NO_TEXT

    schema_config = _resolve_schema_for_extraction(document, raw_text)
    if not schema_config:
        logger.warning(
            "auto_extract_skipped_no_schema",
            extra={
                "document_id": str(document.id),
                "layout": document.layout,
                "document_type": document.document_type,
            },
        )
        _record_extraction(
            document,
            "pending_no_schema",
            layout=document.layout,
            document_type=document.document_type,
            trigger="auto",
        )
        # Sem schema não há extração, mas regras de conteúdo (ex. recibo de
        # pessoa física) ainda classificam o documento pelo texto bruto.
        run_classification_safely(document)
        return EXTRACTION_SKIPPED_NO_SCHEMA

    started = time.monotonic()
    _record_extraction(
        document, "running", schema_id=schema_config.schema_id, trigger="auto"
    )
    try:
        definition = {
            **schema_config.definition,
            "schema_id": schema_config.schema_id,
            "version": schema_config.version,
        }
        result = LangExtractClient().extract_with_schema(
            raw_text=raw_text,
            schema_definition=definition,
            layout=document.layout or "generic",
            document_type=str(document.content_type or "unknown"),
            metadata=extraction_metadata(document),
        )
        with transaction.atomic():
            if guard_from is not None:
                document.lock_expecting(guard_from)
            ExtractionResult.objects.update_or_create(
                document=document,
                defaults={
                    "schema_id": result.get("schema_id") or schema_config.schema_id,
                    "schema_version": result.get("schema_version")
                    or schema_config.version,
                    "fields": result.get("fields") or {},
                    "confidence": result.get("confidence") or 0.0,
                    "requires_human_validation": result.get(
                        "requires_human_validation", True
                    ),
                },
            )
            _record_extraction(
                document,
                "completed",
                schema_id=schema_config.schema_id,
                duration_ms=int((time.monotonic() - started) * 1000),
                confidence=result.get("confidence"),
                trigger="auto",
            )
            document.transition_to(Document.Status.VALIDATION_PENDING)
    except DocumentStatusChanged as exc:
        logger.warning(
            "auto_extract_cancelled_status_changed",
            extra={
                "document_id": str(document.id),
                "status": exc.current,
                "expected": list(exc.expected),
            },
        )
        # Relê o metadata: quem aprovou pode tê-lo alterado, e a cópia em
        # memória ainda é a do "running".
        document.refresh_from_db(fields=["metadata", "status"])
        _record_extraction(
            document,
            "cancelled",
            schema_id=schema_config.schema_id,
            error=str(exc),
            error_type=type(exc).__name__,
            trigger="auto",
        )
        raise
    except Exception as exc:
        logger.error(
            "auto_extract_failed",
            exc_info=True,
            extra={
                "document_id": str(document.id),
                "schema_id": schema_config.schema_id,
                "service_url": LangExtractClient().base_url,
                "error": str(exc),
            },
        )
        _record_extraction(
            document,
            "failed",
            schema_id=schema_config.schema_id,
            error=str(exc),
            error_type=type(exc).__name__,
            duration_ms=int((time.monotonic() - started) * 1000),
            trigger="auto",
        )
        # Propaga para quem chama poder reagir (o @task abaixo precisa da
        # exceção pra contar como falha/retry; chamadores que preferem o
        # comportamento antigo — nunca levantar — devem envolver a chamada em
        # try/except, como as views de reprocessamento manual passam a fazer.
        raise

    run_classification_safely(document)
    # Depois da classificação: o pedido ao ERP já sai com condomínio e conta.
    auto_approve_document_safely(document)
    run_payment_matching_safely(document)
    auto_confirm_payments_safely(document)
    return None


def _extraction_task_body(document_id, *, guard_from=None) -> dict:
    document = Document.objects.get(id=document_id)
    skipped = auto_extract_after_ocr(document, guard_from=guard_from)
    payload = {"document_id": str(document.id)}
    if isinstance(skipped, str) and skipped:
        # AR-90: a task termina `ok`, mas sem extrair nada. O `outcome` chega
        # ao job (`ProcessingJob.payload`) e ao dashboard (etapa SKIPPED).
        payload.update(
            {
                "outcome": skipped,
                "layout": document.layout or None,
                "document_type": document.document_type or None,
            }
        )
        return payload
    extraction_result = ExtractionResult.objects.filter(document=document).first()
    if extraction_result:
        payload.update(
            {
                "schema_id": extraction_result.schema_id,
                "confidence": extraction_result.confidence,
                "fields": extraction_result.fields,
            }
        )
    return payload


# Tasks da fila durável (jobqueue, AR-32): retry + tracing + persistência em
# cima da lógica de `process_document_ocr` / `auto_extract_after_ocr`, com
# max_attempts=1, porque quem repete é a fila (reagendando por `run_after`), não
# o tenacity. O `retry_on` declara só TransientServiceError (AR-27: a chamada é
# paga) e marca o erro como `retryable` no TaskResult, que é o que o worker lê
# para reagendar ou falhar. Com a trava do AR-33: a gravação final só acontece
# se o status ainda estiver em `*_JOB_EXPECTED_FROM`. O langextract manual
# (views.py) segue síncrono e sem trava.
def _ocr_job_body(document_id, tenant_slug: str | None = None) -> dict:
    return _ocr_task_body(
        document_id, tenant_slug=tenant_slug, guard_from=OCR_JOB_EXPECTED_FROM
    )


def _extraction_job_body(document_id) -> dict:
    return _extraction_task_body(document_id, guard_from=EXTRACTION_JOB_EXPECTED_FROM)


ocr_job_task = task("ocr", max_attempts=1, retry_on=(TransientServiceError,))(
    _ocr_job_body
)
extraction_job_task = task(
    "extraction", max_attempts=1, retry_on=(TransientServiceError,)
)(_extraction_job_body)


def run_langextract_for_document(document_id, schema_config_id) -> dict:
    """On-demand LLM extraction for a chosen SchemaConfig.

    Not called by any route today: the manual langextract endpoint (views.py) calls
    the LangExtractClient directly, synchronously. Kept for its tests and as the
    building block if the manual extraction ever moves to the queue.
    """
    document = Document.objects.get(id=document_id)
    schema_config = SchemaConfig.objects.get(id=schema_config_id)
    started = time.monotonic()
    _record_extraction(
        document, "running", schema_id=schema_config.schema_id, trigger="manual"
    )

    try:
        storage = get_storage()
        payload = json.loads(storage.get_bytes(document.raw_text_uri).decode("utf-8"))
        raw_text = str(payload.get("raw_text") or "")
        if not raw_text.strip():
            raise ValueError("document raw text is empty")

        definition = {
            **schema_config.definition,
            "schema_id": schema_config.schema_id,
            "version": schema_config.version,
        }
        result = LangExtractClient().extract_with_schema(
            raw_text=raw_text,
            schema_definition=definition,
            layout=document.layout or "generic",
            document_type=str(document.content_type or "unknown"),
            metadata=extraction_metadata(document),
        )
        ExtractionResult.objects.update_or_create(
            document=document,
            defaults={
                "schema_id": result.get("schema_id") or schema_config.schema_id,
                "schema_version": result.get("schema_version") or schema_config.version,
                "fields": result.get("fields") or {},
                "confidence": result.get("confidence") or 0.0,
                "requires_human_validation": result.get(
                    "requires_human_validation", True
                ),
            },
        )
        if document.status not in (
            Document.Status.VALIDATION_PENDING,
            Document.Status.APPROVED,
            Document.Status.REJECTED,
        ):
            document.transition_to(Document.Status.EXTRACTION_COMPLETED)
        _record_extraction(
            document,
            "completed",
            schema_id=schema_config.schema_id,
            duration_ms=int((time.monotonic() - started) * 1000),
            confidence=result.get("confidence"),
            trigger="manual",
        )
        run_classification_safely(document)
        run_payment_matching_safely(document)
        return result
    except Exception as exc:
        logger.error(
            "langextract_failed",
            exc_info=True,
            extra={
                "document_id": str(document_id),
                "schema_id": schema_config.schema_id,
                "service_url": LangExtractClient().base_url,
                "error": str(exc),
            },
        )
        _record_extraction(
            document,
            "failed",
            schema_id=schema_config.schema_id,
            error=str(exc),
            error_type=type(exc).__name__,
            duration_ms=int((time.monotonic() - started) * 1000),
            trigger="manual",
        )
        raise


def _resolve_schema_for_extraction(
    document: Document, raw_text: str
) -> SchemaConfig | None:
    """
    Priority:
    1. Explicit LayoutConfig via document.layout (admin-configured)
    2. Text-based classifier (`models.classifier.classify`, shared with classify_text_view)
    3. LayoutConfig by document.document_type (fallback for custom schemas)
    """
    if document.layout:
        cfg = (
            LayoutConfig.objects.filter(layout=document.layout, is_active=True)
            .select_related("schema_config")
            .first()
        )
        if cfg and cfg.schema_config:
            return cfg.schema_config

    schema_id = classify(raw_text)
    if schema_id:
        sc = SchemaConfig.objects.filter(schema_id=schema_id, is_active=True).first()
        if sc:
            return sc

    if document.document_type:
        cfg = (
            LayoutConfig.objects.filter(
                document_type=document.document_type, is_active=True
            )
            .select_related("schema_config")
            .first()
        )
        if cfg and cfg.schema_config:
            return cfg.schema_config

    return None
