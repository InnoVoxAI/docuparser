from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any

from opentelemetry import trace


def configure_json_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(level=level, format="%(message)s")


SERVICE_LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"


def configure_service_logging() -> None:
    """Handler no root para os serviços FastAPI (AR-68).

    Sem isto, o uvicorn só configura os loggers dele: o INFO da aplicação some e
    o WARNING sai pelo handler de último recurso, sem nível nem horário. Nível em
    `DOCUPARSE_LOG_LEVEL` (o mesmo nome do core), padrão INFO; valor inválido
    cai no INFO.
    """
    name = os.environ.get("DOCUPARSE_LOG_LEVEL", "INFO").strip().upper()
    level = logging.getLevelName(name)
    if not isinstance(level, int):
        level = logging.INFO
    logging.basicConfig(level=level, format=SERVICE_LOG_FORMAT)


def log_event(
    logger: logging.Logger,
    message: str,
    *,
    level: int = logging.INFO,
    tenant_id: str | None = None,
    document_id: str | None = None,
    correlation_id: str | None = None,
    event_type: str | None = None,
    **extra: Any,
) -> None:
    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "message": message,
        "tenant_id": tenant_id,
        "document_id": document_id,
        "correlation_id": correlation_id,
        "event_type": event_type,
        **_trace_context_fields(),
        **extra,
    }
    logger.log(
        level,
        json.dumps(
            {key: value for key, value in payload.items() if value is not None},
            default=str,
        ),
    )


def _trace_context_fields() -> dict[str, str]:
    """trace_id/span_id do span ativo, quando existir (research.md R8)."""
    span_context = trace.get_current_span().get_span_context()
    if not span_context.is_valid:
        return {}
    return {
        "trace_id": format(span_context.trace_id, "032x"),
        "span_id": format(span_context.span_id, "016x"),
    }
