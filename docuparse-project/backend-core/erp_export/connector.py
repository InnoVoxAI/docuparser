"""Conector do Superlógica: executa um pedido de lançamento (`erp.integration.requested`).

Ordem de segurança, da mais barata à que fala com o ERP:

1. política (modo, dry-run, host, habilitação): decide se pode haver envio;
2. montagem e validação da despesa (sem rede);
3. dry-run: registra o que seria enviado e para;
4. credenciais e fornecedor (só leitura no ERP);
5. consulta de duplicidade (só leitura no ERP);
6. marca "envio iniciado" no banco e só então faz o POST;
7. anexa os comprovantes (PDF da nota e dos boletos) à despesa criada.

O passo 6 deixa o rastro que permite reconciliar uma resposta perdida: na próxima
tentativa o passo 5 acha a despesa no ERP e o conector marca como enviada, sem reenviar.
O passo 7 também roda na reconciliação (a resposta perdida veio antes dos anexos) e
grava um marcador ao terminar, porque anexar duas vezes duplica os arquivos no ERP.
Falha nos anexos não desfaz a despesa: ela fica enviada, com o aviso do que faltou.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.utils import timezone
from documents.models import (
    SETTINGS_SINGLETON_ID,
    Document,
    ERPIntegrationAttempt,
    IntegrationSettings,
)
from documents.services.erp_retry import FINGERPRINT_KEY, STARTED_KEY
from docuparse_storage import get_storage
from erp_import.credentials import (
    CredentialsError,
    SuperlogicaTokens,
    load_superlogica_tokens,
)
from erp_import.sources.base import SourceAuthError, SourceError
from erp_import.sources.superlogica import SuperlogicaClient

from erp_export import payload as contract
from erp_export.draft import Attachment, ExpenseDraft, build_draft
from erp_export.errors import DraftInvalid, ExportError
from erp_export.lookup import Reader, find_existing_expense, resolve_supplier
from erp_export.policy import WritePolicy, evaluate_policy
from erp_export.writer import SuperlogicaWriter

logger = logging.getLogger(__name__)

# Resultado dos anexos, gravado na tentativa assim que a chamada de anexar volta.
ATTACHMENTS_KEY = "attachments"


@dataclass(frozen=True)
class ConnectorResult:
    # sent | failed | dry_run | mock | ignored
    kind: str
    external_id: str = ""
    error: ExportError | None = None
    reconciled: bool = False
    detail: dict[str, Any] = field(default_factory=dict)


ReaderFactory = Callable[[SuperlogicaTokens, str], Reader]
WriterFactory = Callable[[SuperlogicaTokens, str], SuperlogicaWriter]


def _default_reader(tokens: SuperlogicaTokens, base_url: str) -> Reader:
    return SuperlogicaClient(tokens.app_token, tokens.access_token, base_url)


def _default_writer(tokens: SuperlogicaTokens, base_url: str) -> SuperlogicaWriter:
    return SuperlogicaWriter(tokens.app_token, tokens.access_token, base_url)


def _failed(error: ExportError) -> ConnectorResult:
    return ConnectorResult("failed", error=error)


def _save_attempt(attempt: ERPIntegrationAttempt, **changes: Any) -> None:
    for name, value in changes.items():
        setattr(attempt, name, value)
    attempt.save(update_fields=[*changes, "updated_at"])


def _mark_started(attempt: ERPIntegrationAttempt, fingerprint: str) -> None:
    payload = dict(attempt.response_payload or {})
    payload[STARTED_KEY] = timezone.now().isoformat()
    payload[FINGERPRINT_KEY] = fingerprint
    _save_attempt(attempt, response_payload=payload)


def _clear_started(attempt: ERPIntegrationAttempt) -> None:
    payload = dict(attempt.response_payload or {})
    had_marker = payload.pop(STARTED_KEY, None) is not None
    payload.pop(FINGERPRINT_KEY, None)
    if had_marker:
        _save_attempt(attempt, response_payload=payload)


def _dry_run(attempt: ERPIntegrationAttempt, draft: ExpenseDraft) -> ConnectorResult:
    # Monta o corpo só para provar que o mapeamento não quebra; ele não é guardado.
    contract.build_expense_body(draft, contract.Supplier("dry-run", draft.supplier_name))
    preview = draft.summary()
    _save_attempt(
        attempt,
        status=ERPIntegrationAttempt.Status.DRY_RUN,
        response_payload={"dry_run": True, "preview": preview},
    )
    return ConnectorResult("dry_run", detail={"preview": preview})


def _read_file(attachment: Attachment) -> tuple[bytes | None, str]:
    """Bytes do PDF no armazenamento, ou o motivo de não poder anexá-lo."""
    try:
        content = get_storage().get_bytes(attachment.file_uri)
    except Exception:
        return None, "Arquivo não encontrado no armazenamento."
    if len(content) > contract.MAX_FILE_BYTES:
        return None, "Arquivo maior que 15 MB, o limite do Superlógica."
    return content, ""


def _attach_documents(
    attempt: ERPIntegrationAttempt,
    draft: ExpenseDraft,
    supplier: contract.Supplier,
    expense_id: str,
    writer: SuperlogicaWriter,
) -> dict[str, Any]:
    """Envia os PDFs do processo e os anexa à despesa. Nunca levanta.

    `status`: `ok` (todos anexados), `partial` (algum ficou de fora) ou `failed`
    (nenhum anexado). Já anexados numa tentativa anterior: devolve o que foi gravado.
    """
    done = (attempt.response_payload or {}).get(ATTACHMENTS_KEY)
    if done:
        return done

    file_ids: list[str] = []
    attached: list[str] = []
    skipped: list[dict[str, str]] = []
    for attachment in draft.attachments:
        content, reason = _read_file(attachment)
        if content is None:
            skipped.append({"document_id": attachment.document_id, "reason": reason})
            continue
        try:
            file_ids.append(
                writer.upload_file(
                    attachment.filename,
                    content,
                    attachment.content_type,
                    responsible_id=supplier.id,
                )
            )
            attached.append(attachment.document_id)
        except ExportError as error:
            skipped.append(
                {"document_id": attachment.document_id, "reason": error.message}
            )

    if file_ids:
        try:
            writer.attach_files(expense_id, file_ids)
        except ExportError as error:
            # Os arquivos ficaram no ERP sem ligação com a despesa.
            skipped.extend(
                {"document_id": doc_id, "reason": error.message} for doc_id in attached
            )
            attached = []

    if not skipped:
        status = "ok"
    elif attached:
        status = "partial"
    else:
        status = "failed"
    result = {"status": status, "attached": attached, "skipped": skipped}
    payload = dict(attempt.response_payload or {})
    payload[ATTACHMENTS_KEY] = result
    _save_attempt(attempt, response_payload=payload)
    if skipped:
        logger.warning(
            "erp_attachments_incomplete document_id=%s status=%s skipped=%s",
            draft.document_id,
            status,
            len(skipped),
        )
    return result


def _condominium_refused(policy: WritePolicy, condominium_id: str) -> ExportError | None:
    """Sandbox no host de produção: só os condomínios de teste podem receber despesa."""
    if not policy.allowed_condominiums:
        return None
    if str(condominium_id).strip().lower() in policy.allowed_condominiums:
        return None
    return ExportError(
        "mode_blocked",
        "O modo teste só lança despesas nos condomínios de teste autorizados.",
    )


def _send(
    attempt: ERPIntegrationAttempt,
    draft: ExpenseDraft,
    policy: WritePolicy,
    reader_factory: ReaderFactory,
    writer_factory: WriterFactory,
) -> ConnectorResult:
    try:
        tokens = load_superlogica_tokens()
    except CredentialsError as exc:
        return _failed(ExportError("credentials_missing", str(exc)))

    try:
        reader = reader_factory(tokens, policy.base_url)
        supplier = resolve_supplier(reader, draft.supplier_tax_id)
        existing_id = find_existing_expense(reader, draft)
    except ExportError as error:
        return _failed(error)
    except SourceAuthError as exc:
        return _failed(ExportError("auth_rejected", str(exc)))
    except SourceError as exc:
        return _failed(
            ExportError(
                "erp_lookup_failed",
                f"Não foi possível consultar o Superlógica antes de lançar: {exc}",
                retryable=True,
            )
        )

    reconciling = STARTED_KEY in (attempt.response_payload or {})
    if existing_id:
        if reconciling:
            # O envio anterior foi aceito, só a resposta se perdeu: não reenviar.
            attachments = _attach_documents(
                attempt,
                draft,
                supplier,
                existing_id,
                writer_factory(tokens, policy.base_url),
            )
            return ConnectorResult(
                "sent",
                external_id=existing_id,
                reconciled=True,
                detail={ATTACHMENTS_KEY: attachments},
            )
        return _failed(
            ExportError(
                "duplicate_in_erp",
                "O Superlógica já tem uma despesa com o mesmo fornecedor, valor e "
                f"vencimento (id {existing_id}). Confira no ERP antes de lançar de novo.",
            )
        )

    if reconciling:
        sent_before = (attempt.response_payload or {}).get(FINGERPRINT_KEY)
        if sent_before and sent_before != draft.fingerprint():
            # Um envio ficou sem resposta e o documento mudou depois: a consulta usa os
            # dados novos e não acha a despesa antiga que o ERP pode ter aceito.
            _clear_started(attempt)
            return _failed(
                ExportError(
                    "changed_after_unknown_send",
                    "O documento mudou depois de um envio que ficou sem resposta. Confira "
                    "no Superlógica se a despesa anterior foi lançada, ajuste lá se for "
                    "preciso e só então envie de novo.",
                )
            )

    body = contract.build_expense_body(draft, supplier)
    # Segunda conferência, no corpo que vai de fato ao ERP.
    refused = _condominium_refused(policy, body.get(contract.CONDOMINIUM_KEY, ""))
    if refused:
        return _failed(refused)
    _mark_started(attempt, draft.fingerprint())
    writer = writer_factory(tokens, policy.base_url)
    try:
        result = writer.post(contract.EXPENSE_PATH, body)
    except ExportError as error:
        if not error.outcome_unknown:
            _clear_started(attempt)
        return _failed(error)
    attachments = _attach_documents(
        attempt, draft, supplier, result.external_id, writer
    )
    return ConnectorResult(
        "sent", external_id=result.external_id, detail={ATTACHMENTS_KEY: attachments}
    )


def execute(
    document_id: Any,
    idempotency_key: str,
    *,
    reader_factory: ReaderFactory = _default_reader,
    writer_factory: WriterFactory = _default_writer,
) -> ConnectorResult:
    config, _ = IntegrationSettings.objects.get_or_create(id=SETTINGS_SINGLETON_ID)
    policy = evaluate_policy(config)

    if policy.mode == IntegrationSettings.SuperlogicaMode.DISABLED:
        return ConnectorResult("ignored", detail={"reason": "mode_disabled"})
    if policy.mode == IntegrationSettings.SuperlogicaMode.MOCK:
        return ConnectorResult("mock")

    document = Document.objects.get(id=document_id)
    attempt = ERPIntegrationAttempt.objects.get(idempotency_key=idempotency_key)
    try:
        draft = build_draft(document)
    except DraftInvalid as invalid:
        return ConnectorResult(
            "failed",
            error=invalid.errors[0],
            detail={"errors": [error.as_dict() for error in invalid.errors]},
        )

    if policy.dry_run:
        return _dry_run(attempt, draft)
    if not policy.send_allowed:
        return _failed(ExportError("mode_blocked", policy.blocked_reason))
    refused = _condominium_refused(policy, draft.condominium_external_id)
    if refused:
        return _failed(refused)
    return _send(attempt, draft, policy, reader_factory, writer_factory)
