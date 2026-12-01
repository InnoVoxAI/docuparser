"""Entrada de `document.received` no core: o handler HTTP e o replay de pendências.

`ingest_document_received` é o corpo de `document_received_event_view` (AR-61):
a view e o comando `replay_pending_ingest` passam pelo mesmo caminho, então o
replay respeita `skip_auto_process`, `DOCUPARSE_AUTO_PROCESS_OCR` e a checagem de
duplicado do mesmo jeito que o upload.

O marcador `documents/{slug}/{id}/pending-core-sync.json` é gravado pelo
backend-com quando o aviso ao core termina em `timeout` ou `failed` (AR-60).

`ingest_document_upload` (AR-62) é o caminho normal desde a opção (a) do D-03: o
com manda o evento e os bytes, o core grava o original e cria o documento. O com
só grava no storage quando o core não responde, e aí o replay segue valendo.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone
from docuparse_storage import (
    DOCUMENT_PENDING_CORE_SYNC_FILENAME,
    document_original_key,
    get_storage,
)
from jobqueue.models import ProcessingJob
from jobqueue.services import enqueue

from documents.models import Document
from documents.services.event_consumers import (
    DuplicateDocumentError,
    consume_document_received,
)

logger = logging.getLogger(__name__)


def ingest_document_received(
    payload: dict[str, Any], *, skip_auto_process: bool = False
) -> Document:
    """Cria o documento do evento e, se for o caso, enfileira o OCR.

    AR-31: o job de OCR e o documento entram no mesmo commit (o atomic do
    consume vira savepoint deste). Um evento repetido devolve o documento
    existente, e o enqueue devolve o job ativo sem duplicar. Levanta
    `DuplicateDocumentError` quando o arquivo já existe no tenant.
    """
    with transaction.atomic():
        document = consume_document_received(payload)
        if (
            settings.DOCUPARSE_AUTO_PROCESS_OCR
            and not document.raw_text_uri
            and not skip_auto_process
        ):
            enqueue(
                document,
                ProcessingJob.Step.OCR,
                triggered_by="document.received",
            )
    return document


# -- upload com os bytes (AR-62) ---------------------------------------------


class InvalidDocumentUpload(ValueError):
    """Evento ou arquivo do upload inconsistentes; a view responde 400."""


def ingest_document_upload(
    payload: dict[str, Any], content: bytes, *, skip_auto_process: bool = False
) -> tuple[Document, bool]:
    """Grava o original e cria o documento do evento (AR-62).

    Devolve `(documento, criado)`. O `document_id` do com é a chave de
    idempotência: se o documento já existe (resposta perdida e nova tentativa),
    devolve o existente sem gravar nada. O sha256 e o tamanho vêm dos bytes
    recebidos; os do evento, quando vierem, precisam bater. Se a criação falhar
    (duplicado ou qualquer erro), o objeto gravado é apagado, porque nenhum
    documento o referencia. Levanta `DuplicateDocumentError` e
    `InvalidDocumentUpload`. Roda no tenant corrente (o do `X-Tenant`).
    """
    tenant_slug = getattr(getattr(connection, "tenant", None), "slug", "")
    try:
        document_id = str(payload["document_id"])
        file_ref = payload["data"]["file"]
    except (KeyError, TypeError) as exc:
        raise InvalidDocumentUpload(f"evento sem {exc}") from exc
    if not tenant_slug or str(payload.get("tenant_id") or "") != tenant_slug:
        raise InvalidDocumentUpload(
            "tenant_id do evento difere do tenant da requisição"
        )

    existing = Document.objects.filter(id=document_id).first()
    if existing is not None:
        logger.info(
            "document_upload_already_present | tenant=%s | document_id=%s",
            tenant_slug,
            document_id,
        )
        return existing, False

    sha256 = hashlib.sha256(content).hexdigest()
    if file_ref.get("sha256") and file_ref["sha256"] != sha256:
        raise InvalidDocumentUpload("sha256 do evento difere do arquivo recebido")
    if file_ref.get("size_bytes") is not None and int(file_ref["size_bytes"]) != len(
        content
    ):
        raise InvalidDocumentUpload("size_bytes do evento difere do arquivo recebido")

    storage = get_storage()
    stored = storage.put_bytes(document_original_key(tenant_slug, document_id), content)
    event = copy.deepcopy(payload)
    event["data"]["file"].update(
        uri=stored.uri, sha256=stored.sha256, size_bytes=stored.size_bytes
    )
    try:
        document = ingest_document_received(event, skip_auto_process=skip_auto_process)
    except BaseException:
        _discard_uploaded_original(storage, stored.uri, tenant_slug, document_id)
        raise
    return document, True


def _discard_uploaded_original(
    storage,
    uri: str,
    tenant_slug: str,
    document_id: str,  # noqa: ANN001
) -> None:
    try:
        storage.delete(uri)
    except Exception:  # noqa: BLE001 - o erro original é o que importa
        logger.exception(
            "document_upload_original_delete_failed | tenant=%s | document_id=%s | uri=%s",
            tenant_slug,
            document_id,
            uri,
        )


# -- replay das pendências do com ---------------------------------------------


def is_pending_marker_key(key: str) -> bool:
    return key.rsplit("/", 1)[-1] == DOCUMENT_PENDING_CORE_SYNC_FILENAME


@dataclass
class ReplayResult:
    imported: list[str] = field(default_factory=list)
    already_present: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    too_recent: list[str] = field(default_factory=list)
    errors: list[dict[str, str]] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.imported or self.already_present or self.duplicates)


def replay_pending_ingest(
    storage,  # noqa: ANN001
    tenant_slug: str,
    *,
    older_than: timedelta,
    dry_run: bool = False,
    now: datetime | None = None,
) -> ReplayResult:
    """Importa os uploads cujo aviso ao core falhou, no tenant corrente.

    Precisa rodar dentro do `tenant_context` do tenant de `tenant_slug`. Para
    cada marcador mais velho que `older_than`:
      - `Document` existe (o core criou, a resposta se perdeu) → apaga o marcador;
      - não existe → `ingest_document_received` e apaga o marcador;
      - duplicado → apaga o original e o marcador (mesmo efeito do 409 no com).
    Um marcador ilegível fica onde está e vai para `errors`.
    """
    now = now or timezone.now()
    result = ReplayResult()
    prefix = f"documents/{tenant_slug}/"
    marker_keys = [
        key for key in storage.iter_keys(prefix) if is_pending_marker_key(key)
    ]
    for key in marker_keys:
        try:
            marker = json.loads(storage.get_bytes(key).decode("utf-8"))
            event = marker["event"]
            document_id = str(event["document_id"])
            created_at = datetime.fromisoformat(marker["created_at"])
        except FileNotFoundError:
            continue  # outro replay apagou entre a listagem e a leitura
        except Exception as exc:  # noqa: BLE001 - marcador corrompido
            logger.error(
                "replay_pending_ingest_bad_marker | tenant=%s | key=%s | error=%s",
                tenant_slug,
                key,
                repr(exc),
            )
            result.errors.append({"key": key, "error": repr(exc)})
            continue

        if now - created_at < older_than:
            result.too_recent.append(document_id)
            continue

        try:
            outcome = _replay_one(
                storage,
                key,
                event,
                document_id,
                skip_auto_process=bool(marker.get("skip_auto_process")),
                dry_run=dry_run,
            )
        except Exception as exc:  # noqa: BLE001 - segue para o próximo marcador
            logger.exception(
                "replay_pending_ingest_failed | tenant=%s | document_id=%s | key=%s",
                tenant_slug,
                document_id,
                key,
            )
            result.errors.append(
                {"key": key, "document_id": document_id, "error": repr(exc)}
            )
            continue
        getattr(result, outcome).append(document_id)
        logger.info(
            "replay_pending_ingest_marker | tenant=%s | document_id=%s | outcome=%s | "
            "dry_run=%s | core_sync_status=%s | marker_age_s=%s",
            tenant_slug,
            document_id,
            outcome,
            dry_run,
            marker.get("core_sync_status"),
            round((now - created_at).total_seconds()),
        )
    return result


def _replay_one(
    storage,  # noqa: ANN001
    key: str,
    event: dict[str, Any],
    document_id: str,
    *,
    skip_auto_process: bool,
    dry_run: bool,
) -> str:
    if Document.objects.filter(id=document_id).exists():
        if not dry_run:
            storage.delete(key)
        return "already_present"
    if dry_run:
        return "imported"
    try:
        ingest_document_received(event, skip_auto_process=skip_auto_process)
    except DuplicateDocumentError:
        original_uri = (event.get("data") or {}).get("file", {}).get("uri")
        if original_uri:
            storage.delete(original_uri)
        storage.delete(key)
        return "duplicates"
    storage.delete(key)
    return "imported"
