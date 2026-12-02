# =============================================================================
# API: api/app.py
# =============================================================================
# Configuração principal do FastAPI para o backend OCR.
#
# Origem: unifica main.py + configuração (Fase 6 do refactor).
# O main.py original permanece intacto para backward compat.
#
# O que há aqui:
#   - Configuração do FastAPI (app, middlewares, CORS)
#   - Registro de routers (api/routes/): OCR e extração por LLM
#   - Configurações globais (logging, exception handlers)
#
# Regra: zero lógica de negócio — só setup da aplicação web.
# =============================================================================

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from docuparse_observability.tracing import configure_tracing, is_telemetry_enabled
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor


def _load_project_env() -> None:
    env_path = Path(__file__).resolve().parents[2] / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_project_env()

configure_tracing("backend-ocr")

from application.process_document import ENGINE_REGISTRY  # noqa: E402
from domain.engine_resolver import ENGINE_DEFAULTS  # noqa: E402

from api.internal_auth import (  # noqa: E402
    log_internal_token_config,
    require_internal_token,
)
from api.routes.document import router as document_router  # noqa: E402
from api.routes.extract import router as extract_router  # noqa: E402

# Configurar logging
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


def _csv_env(name: str, default: str) -> list[str]:
    values = [value.strip() for value in os.getenv(name, default).split(",")]
    return [value for value in values if value]


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Gerenciamento do ciclo de vida da aplicação."""
    logger.info("Iniciando DocuParse OCR Backend...")
    log_internal_token_config("backend-ocr")
    if not os.getenv("EXTRACTION_MODEL", "").strip():
        # Não entra no /ready: o OCR funciona sem ele, só o /extract falha (500).
        logger.warning("EXTRACTION_MODEL is not set — /api/v1/extract will fail")
    yield
    logger.info("Finalizando DocuParse OCR Backend...")


# Criar aplicação FastAPI
app = FastAPI(
    title="DocuParse OCR Backend",
    description="API para processamento OCR de documentos usando múltiplos engines",
    version="1.0.0",
    lifespan=lifespan,
)
if is_telemetry_enabled():
    FastAPIInstrumentor.instrument_app(app)

# Configurar CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=_csv_env(
        "CORS_ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    ),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Registrar routers. Token interno nas rotas de negócio (AR-64); /health, /ready
# e / ficam abertos.
app.include_router(
    document_router,
    prefix="/api/v1",
    tags=["documents"],
    dependencies=[Depends(require_internal_token)],
)
# Extração por LLM, que veio do langextract-service (AR-50).
app.include_router(
    extract_router,
    prefix="/api/v1",
    tags=["extraction"],
    dependencies=[Depends(require_internal_token)],
)


# Health check endpoint
@app.get("/health")
async def health_check():
    """Endpoint de health check."""
    return {"status": "healthy", "service": "docuparse-ocr-backend"}


@app.get("/ready")
async def readiness_check():
    """Readiness (AR-72): os motores padrão carregaram e a config deles existe.

    Os motores são registrados no import (`ENGINE_REGISTRY`); um que falhou ao
    carregar não volta sozinho, então o pod fica fora do Service e o rolling
    deploy para na versão anterior em vez de servir OCR quebrado."""
    default_engines = sorted(set(ENGINE_DEFAULTS.values()))
    engines_missing = [name for name in default_engines if name not in ENGINE_REGISTRY]
    missing: list[str] = []
    if "openrouter" in default_engines:
        missing.extend(
            name
            for name in ("OPENROUTER_API_KEY", "OPENROUTER_MODEL")
            if not os.getenv(name, "").strip()
        )

    if missing or engines_missing:
        logger.warning(
            "readiness_failed missing_config=%s engines_missing=%s",
            missing,
            engines_missing,
        )
        return JSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "service": "docuparse-ocr-backend",
                "missing": missing,
                "engines_missing": engines_missing,
                "engines": sorted(ENGINE_REGISTRY),
            },
        )

    return {
        "status": "ready",
        "service": "docuparse-ocr-backend",
        "engines": sorted(ENGINE_REGISTRY),
    }


# Root endpoint
@app.get("/")
async def root():
    """Endpoint raiz com informações da API."""
    return {
        "service": "DocuParse OCR Backend",
        "version": "1.0.0",
        "description": "API para processamento OCR de documentos",
        "endpoints": {
            "POST /api/v1/process": "Processar documento OCR",
            "GET /api/v1/engines": "Listar engines disponíveis",
            "POST /api/v1/extract": "Extrair campos com LLM (SchemaConfig)",
            "GET /health": "Health check",
            "GET /ready": "Readiness check",
        },
    }


# Global exception handler
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Handler global para exceções não tratadas.

    Nenhuma chamada manual a `span.record_exception()` é necessária aqui
    (US4): `FastAPIInstrumentor` já insere um middleware dedicado
    (`ExceptionHandlerMiddleware`) que grava o evento de exceção e marca
    `status=ERROR` no span ativo antes de qualquer exception_handler rodar
    — mesmo quando, como aqui, a exceção é capturada e convertida numa
    resposta 500 em vez de propagar. Confirmado empiricamente (T057).
    """
    logger.error(f"Exceção não tratada: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={
            "error": "Internal server error",
            "detail": str(exc) if app.debug else "An unexpected error occurred",
        },
    )


# Configurar modo debug se necessário
if __name__ == "__main__":
    import uvicorn

    uvicorn.run("api.app:app", host="0.0.0.0", port=8000, reload=True, log_level="info")
