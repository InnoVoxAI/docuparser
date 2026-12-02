from __future__ import annotations

import os
from pathlib import Path

_config_parents = Path(__file__).resolve().parents
# parents[3] assume a profundidade do checkout local (backend-com/../../../);
# em containers (`/app/config.py`) essa profundidade não existe — cai para o
# ancestral mais raso disponível, o que é inofensivo porque
# DOCUPARSE_LOCAL_STORAGE_DIR/DOCUPARSE_LOCAL_EVENT_DIR sempre vêm do
# ambiente em Docker (PROJECT_DIR só é usado como default de dev local).
PROJECT_DIR = _config_parents[3] if len(_config_parents) > 3 else _config_parents[-1]


def _env(key: str, default: str = "") -> str:
    """Read an env var and strip surrounding whitespace and optional shell quotes.

    Docker Compose env_file can pass values with literal quote characters
    (e.g. KEY="value") that os.environ preserves verbatim. This helper
    normalises those so the app always works regardless of how the shell
    or Docker runtime delivered the value.
    """
    raw = os.environ.get(key)
    if raw is None:
        return default
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        value = value[1:-1].strip()
    return value


def _positive_float_env(key: str, default: float) -> float:
    """Número positivo do ambiente; vazio, inválido ou <= 0 cai no padrão."""
    try:
        value = float(_env(key, str(default)))
    except ValueError:
        return default
    return value if value > 0 else default


# Exporta o default local do serviço para o ambiente, de modo que
# docuparse_storage.get_storage() (que lê a config exclusivamente de
# DOCUPARSE_LOCAL_STORAGE_DIR no ambiente) preserve o caminho histórico deste
# serviço sem precisar receber o diretório por argumento.
os.environ.setdefault(
    "DOCUPARSE_LOCAL_STORAGE_DIR", str(PROJECT_DIR / ".docuparse-storage")
)


class Settings:
    service_name = "docuparse-backend-com"
    local_storage_dir = Path(_env("DOCUPARSE_LOCAL_STORAGE_DIR"))
    # Storage compartilhado de objetos (feature 011). Backend selecionado por
    # DOCUPARSE_STORAGE_BACKEND (default "local"); consumido por
    # docuparse_storage.get_storage(). Credenciais/endpoint sempre do ambiente.
    storage_backend = _env("DOCUPARSE_STORAGE_BACKEND", "local").lower()
    s3_endpoint_url = _env("S3_ENDPOINT_URL")
    s3_bucket = _env("S3_BUCKET")
    s3_region = _env("S3_REGION")
    local_event_dir = Path(
        _env("DOCUPARSE_LOCAL_EVENT_DIR", str(PROJECT_DIR / ".docuparse-events"))
    )
    max_upload_bytes = int(_env("DOCUPARSE_MAX_UPLOAD_BYTES", str(20 * 1024 * 1024)))
    email_webhook_token = _env("DOCUPARSE_EMAIL_WEBHOOK_TOKEN")
    whatsapp_webhook_token = _env("DOCUPARSE_WHATSAPP_WEBHOOK_TOKEN")
    internal_service_token = _env("DOCUPARSE_INTERNAL_SERVICE_TOKEN")
    # Mesma SECRET_KEY (e algoritmo) do backend-core: é com ela que o JWT do
    # usuário é assinado lá e verificado aqui (HS256, simétrico). DEVE ter o
    # mesmo valor nos dois serviços — o env é compartilhado entre os services.
    secret_key = _env("SECRET_KEY", "django-insecure-test-key")
    jwt_algorithm = _env("JWT_ALGORITHM", "HS256")
    backend_core_document_received_url = _env(
        "BACKEND_CORE_DOCUMENT_RECEIVED_URL",
        "http://127.0.0.1:8000/api/ocr/events/document-received",
    )
    # AR-62: upload com os bytes. Vazia, deriva da BACKEND_CORE_DOCUMENT_RECEIVED_URL
    # trocando `document-received` por `document-upload`.
    backend_core_document_upload_url = _env("BACKEND_CORE_DOCUMENT_UPLOAD_URL")
    # AR-62: o pedido agora leva o arquivo (até DOCUPARSE_MAX_UPLOAD_BYTES, 20 MB) e
    # a escrita no storage do core; os 15 s do AR-68 (DOCUPARSE_CORE_SYNC_TIMEOUT_SECONDS,
    # removida) não bastam. Fica abaixo dos 120 s do
    # gunicorn do core.
    core_upload_timeout_seconds = _positive_float_env(
        "DOCUPARSE_CORE_UPLOAD_TIMEOUT_SECONDS", 60.0
    )
    backend_core_email_settings_url = _env(
        "BACKEND_CORE_EMAIL_SETTINGS_URL",
        "http://127.0.0.1:8000/api/ocr/settings/email",
    )
    imap_password = _env("imap_reader_password")
    imap_poll_limit = int(_env("imap_reader_poll_limit", "10"))
    imap_mark_as_read = _env("imap_reader_mark_as_read", "false").lower() in {
        "1",
        "true",
        "yes",
    }
    imap_timeout_seconds = int(_env("DOCUPARSE_IMAP_TIMEOUT_SECONDS", "20"))
    twilio_account_sid = _env("TWILIO_ACCOUNT_SID")
    twilio_auth_token = _env("TWILIO_AUTH_TOKEN")
    twilio_from_number = _env("TWILIO_FROM_NUMBER")
    twilio_poll_limit = int(_env("TWILIO_POLL_LIMIT", "20"))
    cors_allowed_origins = [
        value.strip()
        for value in _env(
            "CORS_ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
        ).split(",")
        if value.strip()
    ]


settings = Settings()
