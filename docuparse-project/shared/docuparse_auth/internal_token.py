"""Validação do ``DOCUPARSE_INTERNAL_SERVICE_TOKEN`` nos serviços internos (AR-64).

Regras (mesmo modelo do AR-02 no core):

- token configurado e ``Authorization: Bearer <token>`` correto -> ``OK``;
- Bearer presente e errado -> ``UNAUTHORIZED`` (sempre, em qualquer modo);
- sem header (ou sem Bearer) e modo ``enforce`` -> ``UNAUTHORIZED``;
- sem header e modo ``warn`` -> ``MISSING_TOLERATED`` (passa, o serviço loga).
  Serve para o rollout em que o chamador antigo ainda não manda o token, e para
  a rotação do token;
- token não configurado fora de dev -> ``NOT_CONFIGURED`` (falha fechada: erro de
  configuração do deploy);
- token não configurado em dev/local/test -> ``OK`` (aberto).

Ambiente ausente conta como produção, porque o k8s não define
``DEPLOYMENT_ENVIRONMENT``.
"""

from __future__ import annotations

import hmac
from enum import Enum

DEV_ENVIRONMENTS = frozenset({"development", "dev", "local", "test"})

MODE_ENFORCE = "enforce"
MODE_WARN = "warn"


class InternalTokenDecision(str, Enum):
    OK = "ok"
    UNAUTHORIZED = "unauthorized"
    NOT_CONFIGURED = "not_configured"
    MISSING_TOLERATED = "missing_tolerated"


def internal_endpoints_open_without_token(environment: str | None) -> bool:
    return (environment or "").strip().lower() in DEV_ENVIRONMENTS


def internal_token_mode(raw: str | None) -> str:
    """``warn`` só quando pedido explicitamente; qualquer outro valor é ``enforce``."""
    return MODE_WARN if (raw or "").strip().lower() == MODE_WARN else MODE_ENFORCE


def _bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def check_internal_bearer(
    authorization: str | None,
    *,
    configured_token: str | None,
    environment: str | None,
    mode: str | None = MODE_ENFORCE,
) -> InternalTokenDecision:
    configured = (configured_token or "").strip()
    if not configured:
        if internal_endpoints_open_without_token(environment):
            return InternalTokenDecision.OK
        return InternalTokenDecision.NOT_CONFIGURED

    token = _bearer(authorization)
    if token is None:
        if internal_token_mode(mode) == MODE_WARN:
            return InternalTokenDecision.MISSING_TOLERATED
        return InternalTokenDecision.UNAUTHORIZED

    if hmac.compare_digest(token.encode(), configured.encode()):
        return InternalTokenDecision.OK
    return InternalTokenDecision.UNAUTHORIZED
