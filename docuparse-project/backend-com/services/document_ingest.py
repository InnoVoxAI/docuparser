from __future__ import annotations

import hashlib
import json
import logging
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from config import settings
from docuparse_events import event_bus_from_env
from docuparse_observability import log_event
from docuparse_storage import (
    document_original_key,
    document_pending_core_sync_key,
    get_storage,
)
from events import DocumentReceivedEvent

logger = logging.getLogger(__name__)


class DuplicateDocumentError(Exception):
    pass


# AR-60: só falhas rápidas repetem (o core nem recebeu o pedido, ou o proxy não
# achou o pod). Timeout não repete: o core pode estar processando, e mais 15 s
# segurariam o upload. 4xx não repete: a resposta não muda.
CORE_SYNC_MAX_ATTEMPTS = 3
CORE_SYNC_RETRY_DELAYS = (0.5, 1.5)
_RETRYABLE_HTTP_STATUS = frozenset({502, 503, 504})
_sleep = time.sleep  # os testes trocam por um no-op


@dataclass(frozen=True)
class CoreSyncResult:
    status: str  # "synced:<http>", "timeout", "failed" ou "disabled"
    error: str = ""
    attempts: int = 0
    file_uri: str = ""  # AR-62: URI que o core gravou, quando ele responde

    @property
    def needs_replay(self) -> bool:
        return self.status in ("timeout", "failed")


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
    original_key = document_original_key(tenant_id, str(document_id))
    sha256 = hashlib.sha256(content).hexdigest()

    # AR-62: o caminho normal manda os bytes ao core, que grava o original e cria
    # o documento numa transação. Até o core responder, `file.uri` leva só a
    # chave (o storage aceita chave ou URI); o core troca pela URI gravada.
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
                "uri": original_key,
                "content_type": content_type,
                "filename": filename,
                "size_bytes": len(content),
                "sha256": sha256,
            },
            "metadata": metadata or {},
        },
    )
    event_payload = event.model_dump(mode="json")
    # O core primeiro, o evento depois (AR-66): no 409 de duplicado não sobra evento.
    # Desde o AR-62 o com não grava nada antes do core, então não há original a apagar.
    core_sync = _upload_document_to_core(
        event_payload,
        content,
        tenant_slug=tenant_slug,
        skip_auto_process=skip_auto_process,
    )
    core_sync_status = core_sync.status
    file_uri = core_sync.file_uri or original_key
    if core_sync.needs_replay or core_sync_status == "disabled":
        # Opção (a) do D-03/AR-62: só quando o core não recebeu (ou não está
        # ligado) o com grava o original. Em `timeout` o core pode ter gravado a
        # mesma chave com os mesmos bytes, então sobrescrever não faz mal. Uma
        # falha aqui sobe para quem chamou: o documento não está em lugar nenhum.
        storage = get_storage()
        stored = storage.put_bytes(original_key, content)
        file_uri = stored.uri
        event_payload["data"]["file"]["uri"] = stored.uri
        if core_sync.needs_replay:
            # AR-60/61: o `replay_pending_ingest` do core cria o documento depois.
            _write_pending_core_sync_marker(
                storage,
                tenant_id=tenant_id,
                document_id=str(document_id),
                event_payload=event_payload,
                tenant_slug=tenant_slug,
                skip_auto_process=skip_auto_process,
                core_sync=core_sync,
            )
    else:
        event_payload["data"]["file"]["uri"] = file_uri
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
        file_uri=file_uri,
        core_sync_status=core_sync_status,
    )

    return {
        "document_id": str(document_id),
        "event_id": str(event.event_id),
        "file_uri": file_uri,
        "size_bytes": len(content),
        "sha256": sha256,
        "event_type": event.event_type,
        "channel": channel,
        "core_sync_status": core_sync_status,
    }


def _write_pending_core_sync_marker(
    storage,  # noqa: ANN001
    *,
    tenant_id: str,
    document_id: str,
    event_payload: dict,
    tenant_slug: str,
    skip_auto_process: bool,
    core_sync: CoreSyncResult,
) -> None:
    """Grava `documents/{tenant}/{id}/pending-core-sync.json` ao lado do original.

    Uma falha aqui vai para o log como ERROR, e o upload responde como sempre: o
    original e o evento seguem, só não há replay automático desse documento.
    """
    marker = {
        "version": 1,
        "event": event_payload,
        "tenant_slug": tenant_slug,
        "skip_auto_process": skip_auto_process,
        "core_sync_status": core_sync.status,
        "error": core_sync.error,
        "attempts": core_sync.attempts,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    key = document_pending_core_sync_key(tenant_id, document_id)
    try:
        storage.put_bytes(
            key,
            json.dumps(marker, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            ),
        )
    except Exception as exc:
        logger.error(
            "document_pending_core_sync_marker_failed | document_id=%s | tenant=%s | "
            "key=%s | core_sync_status=%s | error_type=%s | error=%s | "
            "o documento não terá replay automático",
            document_id,
            tenant_id,
            key,
            core_sync.status,
            type(exc).__name__,
            exc,
        )
        return
    logger.warning(
        "document_pending_core_sync_marker_written | document_id=%s | tenant=%s | "
        "key=%s | core_sync_status=%s | attempts=%s",
        document_id,
        tenant_id,
        key,
        core_sync.status,
        core_sync.attempts,
    )


def core_document_upload_url() -> str:
    """URL do upload no core (AR-62).

    `BACKEND_CORE_DOCUMENT_UPLOAD_URL` quando definida; senão, a mesma base da
    `BACKEND_CORE_DOCUMENT_RECEIVED_URL` com `document-upload`, para o deploy não
    precisar de chave nova. Vazia desliga o envio ao core.
    """
    if settings.backend_core_document_upload_url:
        return settings.backend_core_document_upload_url
    received = settings.backend_core_document_received_url
    if not received:
        return ""
    base, sep, last = received.rstrip("/").rpartition("/")
    if sep and last == "document-received":
        return f"{base}/document-upload"
    return received


def _multipart_body(event_payload: dict, content: bytes, boundary: str) -> bytes:
    file_ref = (event_payload.get("data") or {}).get("file") or {}
    filename = str(file_ref.get("filename") or "upload").replace('"', "")
    content_type = str(file_ref.get("content_type") or "application/octet-stream")
    event_json = json.dumps(event_payload, separators=(",", ":"))
    return b"".join(
        [
            f"--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="event"\r\n',
            b"Content-Type: application/json; charset=utf-8\r\n\r\n",
            event_json.encode("utf-8"),
            f"\r\n--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode(),
            f"Content-Type: {content_type}\r\n\r\n".encode(),
            content,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )


def _upload_document_to_core(
    event_payload: dict,
    content: bytes,
    *,
    tenant_slug: str = "",
    skip_auto_process: bool = False,
) -> CoreSyncResult:
    """Manda o evento e os bytes ao core, repetindo só as falhas rápidas (AR-60).

    Todas as tentativas mandam o mesmo corpo: o core é idempotente pelo
    `document_id`, então uma resposta perdida seguida de nova tentativa devolve o
    documento já criado (200), sem duplicar.
    """
    url = core_document_upload_url()
    if not url:
        return CoreSyncResult("disabled")

    if skip_auto_process:
        url = f"{url}?skip_auto_process=true"
    boundary = f"docuparse-{uuid4().hex}"
    body = _multipart_body(event_payload, content, boundary)
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if settings.internal_service_token:
        headers["Authorization"] = f"Bearer {settings.internal_service_token}"
        # AR-96: o core exige X-Tenant com o token interno. Só o upload manual
        # tem slug (do JWT); e-mail, IMAP e WhatsApp mandam o tenant em
        # `tenant_id`, que já é o slug (é ele que monta a chave no storage).
        x_tenant = tenant_slug or str(event_payload.get("tenant_id") or "").strip()
        if x_tenant:
            headers["X-Tenant"] = x_tenant
    request = urllib.request.Request(
        url,
        data=body,
        headers=headers,
        method="POST",
    )
    for attempt in range(1, CORE_SYNC_MAX_ATTEMPTS + 1):
        result, retryable = _attempt_core_sync(
            request, event_payload, url, attempt=attempt
        )
        if not retryable or attempt == CORE_SYNC_MAX_ATTEMPTS:
            return result
        _sleep(CORE_SYNC_RETRY_DELAYS[attempt - 1])
    raise AssertionError("unreachable")  # pragma: no cover


def _attempt_core_sync(
    request: urllib.request.Request, event_payload: dict, url: str, *, attempt: int
) -> tuple[CoreSyncResult, bool]:
    """Uma tentativa. Devolve o resultado e se a falha pode ser repetida."""
    timeout = settings.core_upload_timeout_seconds
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            file_uri = _file_uri_from_response(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 409:
            try:
                body = json.loads(exc.read().decode("utf-8"))
                detail = body.get("detail", str(exc))
            except Exception:
                detail = str(exc)
            raise DuplicateDocumentError(detail) from exc
        _log_core_sync_failure(
            event_payload, url, started, exc, attempt=attempt, http_status=exc.code
        )
        return (
            CoreSyncResult("failed", _describe(exc), attempt),
            exc.code in _RETRYABLE_HTTP_STATUS,
        )
    except (OSError, urllib.error.URLError) as exc:
        if _is_timeout(exc):
            # O core pode ter criado o documento e o job: o com só parou de esperar.
            logger.warning(
                "document_received_core_sync_timeout | document_id=%s | tenant=%s | "
                "url=%s | attempt=%s/%s | timeout_s=%s | elapsed_ms=%s | "
                "error_type=%s | error=%s | "
                "o core pode ter criado o documento mesmo assim",
                event_payload.get("document_id"),
                event_payload.get("tenant_id"),
                url,
                attempt,
                CORE_SYNC_MAX_ATTEMPTS,
                timeout,
                _elapsed_ms(started),
                type(exc).__name__,
                exc,
            )
            return CoreSyncResult("timeout", _describe(exc), attempt), False
        _log_core_sync_failure(event_payload, url, started, exc, attempt=attempt)
        return CoreSyncResult("failed", _describe(exc), attempt), _is_fast_failure(exc)
    logger.info(
        "document_received_core_synced | document_id=%s | tenant=%s | status=%s | "
        "attempt=%s | elapsed_ms=%s",
        event_payload.get("document_id"),
        event_payload.get("tenant_id"),
        status,
        attempt,
        _elapsed_ms(started),
    )
    return CoreSyncResult(f"synced:{status}", "", attempt, file_uri), False


def _file_uri_from_response(response) -> str:  # noqa: ANN001
    """`file_uri` do detalhe que o core devolve; vazio se não der para ler."""
    try:
        body = json.loads(response.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 - a URI é só informativa para o com
        return ""
    return str(body.get("file_uri") or "") if isinstance(body, dict) else ""


def _is_fast_failure(exc: BaseException) -> bool:
    """Conexão recusada/resetada/abortada ou DNS: o core não chegou a processar."""
    reason = getattr(exc, "reason", None)
    return any(
        isinstance(candidate, (ConnectionError, socket.gaierror))
        for candidate in (exc, reason)
    )


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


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
    attempt: int,
    http_status: int | None = None,
) -> None:
    # O erro vai no texto: sem configuração de formatter, o `extra` não aparece no log.
    logger.warning(
        "document_received_core_sync_failed | document_id=%s | tenant=%s | url=%s | "
        "attempt=%s/%s | http_status=%s | elapsed_ms=%s | error_type=%s | error=%s",
        event_payload.get("document_id"),
        event_payload.get("tenant_id"),
        url,
        attempt,
        CORE_SYNC_MAX_ATTEMPTS,
        http_status,
        _elapsed_ms(started),
        type(exc).__name__,
        exc,
    )
