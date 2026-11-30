from __future__ import annotations

import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from typing import Any

import jwt
from config import settings
from docuparse_auth import internal_endpoints_open_without_token
from docuparse_observability import configure_service_logging
from docuparse_observability.tracing import configure_tracing, is_telemetry_enabled
from fastapi import (
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.requests import RequestsInstrumentor
from services.document_ingest import DuplicateDocumentError
from services.email_capture import process_email_attachments
from services.imap_polling import ImapPollingError, poll_configured_imap_once
from services.manual_upload import process_manual_upload
from services.twilio_polling import (
    TwilioPollingError,
    download_twilio_media,
    poll_configured_twilio_once,
)
from services.whatsapp_capture import process_whatsapp_media
from starlette.concurrency import run_in_threadpool

configure_service_logging()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _log_startup_config()
    _log_internal_token_config()
    yield


def _log_internal_token_config() -> None:
    """ERROR no startup quando o token falta fora de dev (as rotas darão 503, AR-94)."""
    if settings.internal_service_token:
        return
    environment = os.getenv("DEPLOYMENT_ENVIRONMENT", "")
    if internal_endpoints_open_without_token(environment):
        return
    logger.error(
        "startup: DOCUPARSE_INTERNAL_SERVICE_TOKEN ausente e "
        "DEPLOYMENT_ENVIRONMENT=%r; upload manual e polls do backend-com vão responder 503",
        environment,
    )


def _log_startup_config() -> None:
    """Print resolved config values on startup to diagnose env var issues."""
    raw_fallback = os.environ.get("imap_reader_password")
    password_status = (
        f"[SET, {len(settings.imap_password)} chars]"
        if settings.imap_password
        else "[EMPTY — adicione imap_reader_password no .env raiz do projeto]"
    )

    print(flush=True)
    print("=== backend-com startup config ===", flush=True)
    print(f"  imap_password          : {password_status}", flush=True)
    print(
        f"  imap_reader_password   : {'[presente, raw=' + repr(raw_fallback[:2]) + '...]' if raw_fallback else '[AUSENTE no os.environ]'}",
        flush=True,
    )
    print(f"  imap_poll_limit        : {settings.imap_poll_limit}", flush=True)
    print(f"  imap_mark_as_read      : {settings.imap_mark_as_read}", flush=True)
    print(f"  imap_timeout_seconds   : {settings.imap_timeout_seconds}", flush=True)
    print(f"  cors_allowed_origins   : {settings.cors_allowed_origins}", flush=True)
    print(
        f"  backend_core_email_url : {settings.backend_core_email_settings_url}",
        flush=True,
    )
    print("==================================", flush=True)
    print(flush=True)


configure_tracing("backend-com")
if is_telemetry_enabled():
    RequestsInstrumentor().instrument()

app = FastAPI(
    title="DocuParse Backend COM",
    description="Captura documentos e publica eventos document.received",
    version="0.1.0",
    lifespan=lifespan,
)
if is_telemetry_enabled():
    FastAPIInstrumentor.instrument_app(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*", "traceparent", "tracestate"],
)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Handler global para exceções não tratadas.

    Nenhuma chamada manual a `span.record_exception()` é necessária aqui
    (US4): `FastAPIInstrumentor` já insere um middleware dedicado
    (`ExceptionHandlerMiddleware`) que grava o evento de exceção e marca
    `status=ERROR` no span ativo antes de qualquer exception_handler rodar
    — mesmo quando, como aqui, a exceção é capturada e convertida numa
    resposta 500 em vez de propagar. Confirmado empiricamente (T055).
    """
    logger.error(f"Exceção não tratada: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"error": "Internal server error"},
    )


# /health e /ready são as probes do k8s (liveness e readiness). Rotas `async def`
# não podem chamar I/O bloqueante direto (urllib, imaplib, boto3): isso para o event
# loop e as probes deixam de responder. Use `await run_in_threadpool(...)`.
@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": settings.service_name}


@app.get("/ready")
async def readiness_check():
    return {"status": "ready", "service": settings.service_name}


@app.post("/api/v1/documents/manual")
async def manual_document_upload(
    file: UploadFile = File(...),
    tenant_id: str = Form("tenant-demo"),
    sender: str | None = Form(None),
    metadata_json: str | None = Form(None),
    authorization: str | None = Header(default=None),
):
    _authenticate_caller(authorization)
    tenant_slug = _tenant_slug_from_jwt(_bearer_token(authorization))
    try:
        metadata = json.loads(metadata_json) if metadata_json else {}
        if not isinstance(metadata, dict):
            raise ValueError("metadata_json must decode to an object")
        content = await file.read()
        return await run_in_threadpool(
            process_manual_upload,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            filename=file.filename or "",
            content_type=file.content_type or "application/octet-stream",
            content=content,
            sender=sender,
            metadata=metadata,
        )
    except DuplicateDocumentError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/v1/email/webhook")
async def email_webhook(
    attachments: list[UploadFile] = File(default=[]),
    tenant_id: str = Form("tenant-demo"),
    sender: str | None = Form(None),
    message_id: str | None = Form(None),
    subject: str | None = Form(None),
    provider: str = Form("webhook"),
    x_docuparse_signature: str | None = Header(default=None),
):
    _validate_email_signature(x_docuparse_signature)
    return await _process_email_files(
        attachments=attachments,
        tenant_id=tenant_id,
        sender=sender,
        message_id=message_id,
        subject=subject,
        provider=provider,
    )


@app.post("/api/v1/email/messages")
async def email_messages(
    attachments: list[UploadFile] = File(default=[]),
    tenant_id: str = Form("tenant-demo"),
    sender: str | None = Form(None),
    message_id: str | None = Form(None),
    subject: str | None = Form(None),
):
    return await _process_email_files(
        attachments=attachments,
        tenant_id=tenant_id,
        sender=sender,
        message_id=message_id,
        subject=subject,
        provider="imap",
    )


@app.post("/api/v1/email/poll")
async def poll_email_messages(
    tenant_id: str = "tenant-demo",
    authorization: str | None = Header(default=None),
):
    _authenticate_caller(authorization)
    try:
        return await run_in_threadpool(poll_configured_imap_once, tenant_id=tenant_id)
    except ImapPollingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _process_email_files(
    *,
    attachments: list[UploadFile],
    tenant_id: str,
    sender: str | None,
    message_id: str | None,
    subject: str | None,
    provider: str,
):
    try:
        attachment_payloads = [
            {
                "filename": attachment.filename or "",
                "content_type": attachment.content_type or "application/octet-stream",
                "content": await attachment.read(),
            }
            for attachment in attachments
        ]
        metadata_channel = {
            "provider": provider,
            "sender": sender or "",
            "message_id": message_id or "",
            "subject": subject or "",
            "attachments": [p["filename"] for p in attachment_payloads],
        }
        result = await run_in_threadpool(
            process_email_attachments,
            tenant_id=tenant_id,
            attachments=attachment_payloads,
            sender=sender,
            message_id=message_id,
            subject=subject,
            provider=provider,
            metadata_channel=metadata_channel,
        )
        return {
            "accepted_count": len(result["documents"]),
            "duplicate_count": result["duplicate_count"],
            "documents": result["documents"],
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _validate_email_signature(signature: str | None) -> None:
    if settings.email_webhook_token and signature != settings.email_webhook_token:
        raise HTTPException(status_code=401, detail="invalid email webhook signature")


def _bearer_token(authorization: str | None) -> str:
    if authorization and authorization.startswith("Bearer "):
        return authorization[len("Bearer ") :].strip()
    return ""


def _is_valid_user_jwt(token: str) -> bool:
    """Verifica o JWT do usuário emitido pelo backend-core."""
    if not token:
        return False
    try:
        payload = jwt.decode(
            token, settings.secret_key, algorithms=[settings.jwt_algorithm]
        )
    except jwt.PyJWTError:
        return False
    return payload.get("token_type") == "access"


def _tenant_slug_from_jwt(token: str) -> str:
    """Extract the 'tenant' claim from a user JWT without raising on failure."""
    if not token:
        return ""
    try:
        payload = jwt.decode(
            token, settings.secret_key, algorithms=[settings.jwt_algorithm]
        )
        return str(payload.get("tenant") or "")
    except jwt.PyJWTError:
        return ""


def _authenticate_caller(authorization: str | None) -> None:
    """Autoriza requisições de usuário aceitando o JWT do usuário OU o token
    interno de serviço (mesmo modelo do backend-core).

    - JWT do usuário (frontend)          -> verificado via SECRET_KEY compartilhada
    - token interno (serviço↔serviço)    -> comparado com DOCUPARSE_INTERNAL_SERVICE_TOKEN
    - token interno não configurado      -> aberto só com DEPLOYMENT_ENVIRONMENT de
                                            dev/local/test; fora disso 503 (falha
                                            fechada, como o core desde o AR-02 e o
                                            backend-ocr desde o AR-64; AR-94)

    401 quando o token está configurado e a requisição não traz credencial válida.
    O ambiente é lido a cada request; ausente conta como produção (o k8s não o define).
    """
    if not settings.internal_service_token:
        environment = os.getenv("DEPLOYMENT_ENVIRONMENT")
        if internal_endpoints_open_without_token(environment):
            return
        logger.error("internal_token_not_configured environment=%r", environment or "")
        raise HTTPException(
            status_code=503, detail="internal service token not configured"
        )

    token = _bearer_token(authorization)
    if token and hmac.compare_digest(token, settings.internal_service_token):
        return
    if _is_valid_user_jwt(token):
        return
    raise HTTPException(status_code=401, detail="invalid internal service token")


@app.post("/api/v1/whatsapp/webhook")
async def whatsapp_webhook(
    request: Request,
    x_docuparse_signature: str | None = Header(default=None),
):
    _validate_whatsapp_signature(x_docuparse_signature)
    form = await request.form()
    try:
        tenant_id = str(form.get("tenant_id") or form.get("TenantId") or "tenant-demo")
        message_sid = str(form.get("MessageSid") or "")
        sender = str(form.get("From") or form.get("WaId") or "").replace(
            "whatsapp:", ""
        )
        to_number = str(form.get("To") or "").replace("whatsapp:", "")
        body = str(form.get("Body") or "")
        num_media = int(str(form.get("NumMedia") or "0"))

        def _ingest() -> list[dict]:
            # Baixa a mídia da Twilio e entrega ao core: I/O bloqueante.
            media_items = [
                _media_item_from_form(form, index) for index in range(num_media)
            ]
            return process_whatsapp_media(
                tenant_id=tenant_id,
                media_items=media_items,
                sender=sender,
                message_sid=message_sid,
                body=body,
                to_number=to_number,
            )

        documents = await run_in_threadpool(_ingest)
        return {
            "accepted_count": len(documents),
            "documents": documents,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/v1/whatsapp/poll")
async def poll_whatsapp_messages(
    tenant_id: str = "tenant-demo",
    authorization: str | None = Header(default=None),
):
    _authenticate_caller(authorization)
    try:
        return await run_in_threadpool(poll_configured_twilio_once, tenant_id=tenant_id)
    except TwilioPollingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _media_item_from_form(form: Any, index: int) -> dict:
    content_type = str(form.get(f"MediaContentType{index}") or "")
    filename = str(form.get(f"MediaFilename{index}") or f"whatsapp-media-{index + 1}")
    media_url = form.get(f"MediaUrl{index}")
    content_base64 = form.get(f"MediaContent{index}") or form.get(f"MediaBody{index}")

    # Tenta baixar a mídia da Twilio quando apenas a URL está presente (fluxo real)
    content: bytes | None = None
    if (
        not content_base64
        and media_url
        and settings.twilio_account_sid
        and settings.twilio_auth_token
    ):
        try:
            content, real_filename = download_twilio_media(
                str(media_url), settings.twilio_account_sid, settings.twilio_auth_token
            )
            if real_filename:
                filename = real_filename
        except Exception:
            logger.warning(
                "whatsapp_webhook_media_download_failed",
                extra={"media_url": str(media_url)},
            )

    return {
        "filename": filename,
        "content_type": content_type,
        "media_url": str(media_url) if media_url else None,
        "content_base64": str(content_base64) if content_base64 else None,
        "content": content,
    }


def _validate_whatsapp_signature(signature: str | None) -> None:
    if settings.whatsapp_webhook_token and signature != settings.whatsapp_webhook_token:
        raise HTTPException(
            status_code=401, detail="invalid whatsapp webhook signature"
        )
