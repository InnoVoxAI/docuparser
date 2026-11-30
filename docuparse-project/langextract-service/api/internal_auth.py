# =============================================================================
# API: api/internal_auth.py (langextract-service)
# =============================================================================
# Token interno nas rotas de negócio (AR-64). Regras em
# shared/docuparse_auth/internal_token.py. /health e /ready ficam abertos (probes).
# Cópia de backend-ocr/api/internal_auth.py; some com o AR-50 (D-02).
#
# Env lido a cada request (os testes trocam com monkeypatch):
#   DOCUPARSE_INTERNAL_SERVICE_TOKEN  token compartilhado com o core
#   DEPLOYMENT_ENVIRONMENT            dev/local/test abre sem token
#   DOCUPARSE_INTERNAL_TOKEN_MODE     enforce (padrão) | warn
# =============================================================================

from __future__ import annotations

import logging
import os

from docuparse_auth import InternalTokenDecision, check_internal_bearer
from fastapi import Header, HTTPException, Request

logger = logging.getLogger(__name__)


def require_internal_token(
    request: Request, authorization: str | None = Header(default=None)
) -> None:
    decision = check_internal_bearer(
        authorization,
        configured_token=os.getenv("DOCUPARSE_INTERNAL_SERVICE_TOKEN"),
        environment=os.getenv("DEPLOYMENT_ENVIRONMENT"),
        mode=os.getenv("DOCUPARSE_INTERNAL_TOKEN_MODE"),
    )
    if decision is InternalTokenDecision.OK:
        return
    if decision is InternalTokenDecision.MISSING_TOLERATED:
        logger.warning("internal_token_missing path=%s mode=warn", request.url.path)
        return
    if decision is InternalTokenDecision.NOT_CONFIGURED:
        logger.error("internal_token_not_configured path=%s", request.url.path)
        raise HTTPException(
            status_code=503, detail="internal service token not configured"
        )
    raise HTTPException(status_code=401, detail="invalid internal service token")


def log_internal_token_config(service: str) -> None:
    """ERROR no startup quando o token falta fora de dev (as rotas darão 503)."""
    decision = check_internal_bearer(
        None,
        configured_token=os.getenv("DOCUPARSE_INTERNAL_SERVICE_TOKEN"),
        environment=os.getenv("DEPLOYMENT_ENVIRONMENT"),
        mode="warn",
    )
    if decision is InternalTokenDecision.NOT_CONFIGURED:
        logger.error(
            "startup: DOCUPARSE_INTERNAL_SERVICE_TOKEN ausente e "
            "DEPLOYMENT_ENVIRONMENT=%r; as rotas internas do %s vão responder 503",
            os.getenv("DEPLOYMENT_ENVIRONMENT", ""),
            service,
        )
