from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from uuid import uuid4

from config import settings
from docuparse_events import event_bus_from_env
from docuparse_observability import log_event
from docuparse_storage import document_original_key, get_storage
from events import DocumentReceivedEvent

logger = logging.getLogger(__name__)


class DuplicateDocumentError(Exception):
    pass


ALLOWED_CONTENT_TYPES = {
    "application/pdf",
    "image/jpeg",
    "image/png",
    "image/tiff",
    "image/webp",
}


def ingest_document(
    *,
    tenant_id: str,
    tenant_slug: str = "",
    channel: str,
    filename: str,
    content_type: str,
    content: bytes,
    sender: str | None = None,
    metadata: dict | None = None,
    source_thread_id: str = "",
    skip_auto_process: bool = False,
) -> dict:
    if tenant_slug:
        tenant_id = tenant_slug
    if not tenant_id.strip():
        raise ValueError("tenant_id is required")
    if channel not in {"manual", "email", "whatsapp"}:
        raise ValueError(f"unsupported channel: {channel}")
    if not filename.strip():
        raise ValueError("filename is required")
    if not content:
        raise ValueError("file is empty")
    if len(content) > settings.max_upload_bytes:
        raise ValueError("file exceeds max upload size")
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise ValueError(f"unsupported content_type: {content_type}")

    document_id = uuid4()
    storage = get_storage()
    stored = storage.put_bytes(
        document_original_key(tenant_id, str(document_id)), content
    )

    event = DocumentReceivedEvent(
        tenant_id=tenant_id,
        document_id=document_id,
        correlation_id=uuid4(),
        source="backend-com",
        data={
            "channel": channel,
            "received_at": datetime.now(timezone.utc),
            "sender": sender,
            "source_thread_id": source_thread_id,
            "file": {
                "uri": stored.uri,
                "content_type": content_type,
                "filename": filename,
                "size_bytes": stored.size_bytes,
                "sha256": stored.sha256,
            },
            "metadata": metadata or {},
        },
    )
    event_payload = event.model_dump(mode="json")
    # O core primeiro, o evento depois (AR-66): no 409 de duplicado não sobra evento
    # nem original órfão. Em `timeout` o core pode ter criado o documento, e em
    # `failed` também (resposta perdida), então o evento é publicado do mesmo jeito.
    try:
        core_sync_status = _sync_document_received_to_core(
            event_payload, tenant_slug=tenant_slug, skip_auto_process=skip_auto_process
        )
    except DuplicateDocumentError:
        _discard_original(storage, stored.uri, tenant_id, document_id)
        raise
    event_bus_from_env(settings.local_event_dir).publish(
        "document.received", event_payload
    )
    log_event(
        logger,
        "document.received published",
        tenant_id=tenant_id,
        document_id=str(document_id),
        correlation_id=str(event.correlation_id),
        event_type=event.event_type,
        channel=channel,
        file_uri=stored.uri,
        core_sync_status=core_sync_status,
    )

    return {
        "document_id": str(document_id),
        "event_id": str(event.event_id),
        "file_uri": stored.uri,
        "size_bytes": stored.size_bytes,
        "sha256": stored.sha256,
        "event_type": event.event_type,
        "channel": channel,
        "core_sync_status": core_sync_status,
    }


def _discard_original(storage, uri: str, tenant_id: str, document_id) -> None:  # noqa: ANN001
    """Apaga o original de um upload que o core recusou como duplicado.

    A chave usa o `document_id` novo, que nenhum documento do core referencia.
    Uma falha aqui só vai para o log: o 409 segue para quem chamou.
    """
    try:
        storage.delete(uri)
    except Exception:
        logger.exception(
            "document_duplicate_original_delete_failed",
            extra={"tenant_id": tenant_id, "document_id": str(document_id), "uri": uri},
        )


def _sync_document_received_to_core(
    event_payload: dict, *, tenant_slug: str = "", skip_auto_process: bool = False
) -> str:
    if not settings.backend_core_document_received_url:
        return "disabled"

    url = settings.backend_core_document_received_url
    if skip_auto_process:
        url = f"{url}?skip_auto_process=true"
    body = json.dumps(event_payload, separators=(",", ":")).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if settings.internal_service_token:
        headers["Authorization"] = f"Bearer {settings.internal_service_token}"
        if tenant_slug:
            headers["X-Tenant"] = tenant_slug
    request = urllib.request.Request(
        url,
        data=body,
        headers=headers,
        method="POST",
    )
    timeout = settings.core_sync_timeout_seconds
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
    except urllib.error.HTTPError as exc:
        if exc.code == 409:
            try:
                body = json.loads(exc.read().decode("utf-8"))
                detail = body.get("detail", str(exc))
            except Exception:
                detail = str(exc)
            raise DuplicateDocumentError(detail) from exc
        _log_core_sync_failure(event_payload, url, started, exc, http_status=exc.code)
        return "failed"
    except (OSError, urllib.error.URLError) as exc:
        if _is_timeout(exc):
            # O core pode ter criado o documento e o job: o com só parou de esperar.
            logger.warning(
                "document_received_core_sync_timeout | document_id=%s | tenant=%s | "
                "url=%s | timeout_s=%s | elapsed_ms=%s | error_type=%s | error=%s | "
                "o core pode ter criado o documento mesmo assim",
                event_payload.get("document_id"),
                event_payload.get("tenant_id"),
                url,
                timeout,
                _elapsed_ms(started),
                type(exc).__name__,
                exc,
            )
            return "timeout"
        _log_core_sync_failure(event_payload, url, started, exc)
        return "failed"
    logger.info(
        "document_received_core_synced | document_id=%s | tenant=%s | status=%s | "
        "elapsed_ms=%s",
        event_payload.get("document_id"),
        event_payload.get("tenant_id"),
        status,
        _elapsed_ms(started),
    )
    return f"synced:{status}"


def _is_timeout(exc: BaseException) -> bool:
    """`urlopen` levanta o timeout cru (na leitura) ou dentro de um URLError (no connect)."""
    reason = getattr(exc, "reason", None)
    return isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError)


def _elapsed_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def _log_core_sync_failure(
    event_payload: dict,
    url: str,
    started: float,
    exc: BaseException,
    *,
    http_status: int | None = None,
) -> None:
    # O erro vai no texto: sem configuração de formatter, o `extra` não aparece no log.
    logger.warning(
        "document_received_core_sync_failed | document_id=%s | tenant=%s | url=%s | "
        "http_status=%s | elapsed_ms=%s | error_type=%s | error=%s",
        event_payload.get("document_id"),
        event_payload.get("tenant_id"),
        url,
        http_status,
        _elapsed_ms(started),
        type(exc).__name__,
        exc,
    )
