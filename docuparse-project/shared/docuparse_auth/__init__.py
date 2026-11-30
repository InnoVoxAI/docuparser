"""Autenticação serviço↔serviço por token interno (AR-64).

Python puro, sem FastAPI/Django: cada serviço faz o adaptador do framework.
"""

from docuparse_auth.internal_token import (
    DEV_ENVIRONMENTS,
    InternalTokenDecision,
    check_internal_bearer,
    internal_endpoints_open_without_token,
    internal_token_mode,
)

__all__ = [
    "DEV_ENVIRONMENTS",
    "InternalTokenDecision",
    "check_internal_bearer",
    "internal_endpoints_open_without_token",
    "internal_token_mode",
]
