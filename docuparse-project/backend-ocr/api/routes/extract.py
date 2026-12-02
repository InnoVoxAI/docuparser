# =============================================================================
# API: api/routes/extract.py
# =============================================================================
# Extração de campos por LLM a partir do texto do OCR e do SchemaConfig.
#
# Origem: langextract-service, fundido no backend-ocr no AR-50 (D-02). O core
# chama POST {BACKEND_OCR_URL}/api/v1/extract.
#
# Endpoints:
#   - POST /extract → extract_with_llm() com o schema enviado pelo core
#
# Regra: zero lógica de negócio — só HTTP; a extração está em
# domain/llm_extractor.py.
# =============================================================================

from __future__ import annotations

from domain.llm_extractor import LLMExtractionError, extract_with_llm
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from api.schemas.extract_schema import ExtractRequest, ExtractResponse

router = APIRouter()


@router.post(
    "/extract",
    response_model=ExtractResponse,
    responses={500: {"description": "LLM falhou"}, 503: {"description": "Repetir"}},
)
async def extract_endpoint(request: ExtractRequest) -> ExtractResponse | JSONResponse:
    # extract_with_llm faz chamadas HTTP bloqueantes ao LLM: roda no threadpool
    # para não parar o event loop (senão /health e /ready param de responder e a
    # liveness do k8s reinicia o pod no meio da extração).
    try:
        extracted = await run_in_threadpool(
            extract_with_llm,
            request.raw_text,
            request.schema_definition,
            tenant_id=str(request.metadata.get("tenant_id", "unknown")),
            document_id=str(request.metadata.get("document_id", "unknown")),
        )
    except LLMExtractionError as exc:
        # Falha do LLM vira erro HTTP para o worker do core não marcar o job done.
        # 503 quando vale tentar de novo (o core trata como TransientServiceError e
        # repete); 500 nos outros casos (PermanentServiceError, o job fica failed).
        return JSONResponse(
            status_code=503 if exc.transient else 500,
            content={
                "error": "llm_extraction_failed",
                "detail": str(exc)[:400],
                "retryable": exc.transient,
            },
        )

    return ExtractResponse(
        schema_id=extracted.schema_id,
        schema_version=extracted.schema_version,
        fields=extracted.fields,
        confidence=extracted.confidence,
        requires_human_validation=extracted.requires_human_validation,
        metadata=request.metadata,
    )
