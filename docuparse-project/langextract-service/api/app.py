from __future__ import annotations

import logging

from docuparse_observability import configure_service_logging
from docuparse_observability.tracing import configure_tracing, is_telemetry_enabled
from domain.llm_extractor import LLMExtractionError, extract_with_llm
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from starlette.concurrency import run_in_threadpool

from api.internal_auth import log_internal_token_config, require_internal_token
from api.schemas import ExtractRequest, ExtractResponse

configure_service_logging()
logger = logging.getLogger(__name__)

configure_tracing("langextract-service")
log_internal_token_config("langextract-service")
if is_telemetry_enabled():
    HTTPXClientInstrumentor().instrument()


app = FastAPI(
    title="DocuParse LangExtract Service",
    description="Extrai campos estruturados a partir de texto e layout classificados",
    version="0.1.0",
)
if is_telemetry_enabled():
    FastAPIInstrumentor.instrument_app(app)


@app.exception_handler(LLMExtractionError)
async def llm_extraction_error_handler(request: Request, exc: LLMExtractionError):
    """Falha do LLM vira erro HTTP para o worker do core não marcar o job done.

    503 quando vale tentar de novo (o core trata como TransientServiceError e
    repete); 500 nos outros casos (PermanentServiceError, o job fica failed).
    """
    return JSONResponse(
        status_code=503 if exc.transient else 500,
        content={
            "error": "llm_extraction_failed",
            "detail": str(exc)[:400],
            "retryable": exc.transient,
        },
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Handler global para exceções não tratadas.

    Nenhuma chamada manual a `span.record_exception()` é necessária aqui
    (US4): `FastAPIInstrumentor` já insere um middleware dedicado
    (`ExceptionHandlerMiddleware`) que grava o evento de exceção e marca
    `status=ERROR` no span ativo antes de qualquer exception_handler rodar
    — mesmo quando, como aqui, a exceção é capturada e convertida numa
    resposta 500 em vez de propagar. Confirmado empiricamente (T058).
    """
    logger.error(f"Exceção não tratada: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"error": "Internal server error"},
    )


@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "docuparse-langextract-service"}


@app.get("/ready")
async def readiness_check():
    return {"status": "ready", "service": "docuparse-langextract-service"}


@app.post(
    "/api/v1/extract",
    response_model=ExtractResponse,
    dependencies=[Depends(require_internal_token)],  # AR-64
)
async def extract_endpoint(request: ExtractRequest) -> ExtractResponse:
    # extract_with_llm faz chamadas HTTP bloqueantes ao LLM: roda no threadpool
    # para não parar o event loop (senão /health e /ready param de responder e a
    # liveness do k8s reinicia o pod no meio da extração).
    extracted = await run_in_threadpool(
        extract_with_llm,
        request.raw_text,
        request.schema_definition,
        tenant_id=str(request.metadata.get("tenant_id", "unknown")),
        document_id=str(request.metadata.get("document_id", "unknown")),
    )

    return ExtractResponse(
        schema_id=extracted.schema_id,
        schema_version=extracted.schema_version,
        fields=extracted.fields,
        confidence=extracted.confidence,
        requires_human_validation=extracted.requires_human_validation,
        metadata=request.metadata,
    )
