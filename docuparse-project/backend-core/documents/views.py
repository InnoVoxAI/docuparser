import json
import logging
from io import BytesIO

from catalog.models import SchemaConfig
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Prefetch, Q, TextField
from django.db.models.functions import Cast
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.http import require_GET
from docuparse_orchestrator.context import orchestration_run
from docuparse_orchestrator.decorators import task
from docuparse_storage import get_storage
from erp_import.credentials import CredentialsError, save_superlogica_tokens
from jobqueue.models import ProcessingJob
from jobqueue.services import active_job, enqueue
from models.classifier import classify
from rest_framework import status
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    parser_classes,
    permission_classes,
)
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from users.authentication import DocuparseAuthentication
from users.permissions import (
    require_any_permission,
    require_permission,
    require_permission_by_method,
)

from .models import (
    SETTINGS_SINGLETON_ID,
    Document,
    EmailSettings,
    ExtractionResult,
    IntegrationSettings,
    OCRSettings,
    ValidationDecision,
)
from .pagination import paginate_queryset
from .payment_serializers import payment_process_refs
from .serializers import (
    ApprovalSettingsSerializer,
    DocumentDetailSerializer,
    DocumentListSerializer,
    EmailSettingsSerializer,
    ExtractionFieldVersionSerializer,
    IntegrationSettingsSerializer,
    OCRSettingsSerializer,
    ProcessSummarySerializer,
    ValidationDecisionSerializer,
)
from .services import field_versioning
from .services.auto_approval import (
    auto_confirm_payments_safely,
    current_approval_settings,
)
from .services.document_received import (
    InvalidDocumentUpload,
    ingest_document_received,
    ingest_document_upload,
)
from .services.erp_flow import (
    corrections_allowed,
    erp_states_for,
    prepare_after_approval,
)
from .services.event_consumers import DuplicateDocumentError
from .services.langextract_client import LangExtractClient, extraction_metadata
from .services.ocr_client import OCRClient
from .services.process_dashboard import (
    ORDERING_FIELDS,
    PROCESS_FILTERS,
    STAGE_KEYS,
    STATUS_GROUP_KEYS,
    RetryAlreadyRunningError,
    apply_ordering,
    build_pipeline_detail,
    build_process_stats,
    current_stage_by_document,
    document_ids_matching_filter,
    document_ids_matching_stage,
    document_ids_matching_status_group,
    document_ids_with_error,
    enqueue_retry_step,
    last_status_change_by_document,
)

logger = logging.getLogger(__name__)


@require_GET
def health_view(request):
    return JsonResponse({"status": "healthy", "service": "docuparse-backend-core"})


@require_GET
def ready_view(request):
    """Readiness (AR-72): o core só recebe tráfego com o banco respondendo.

    `SELECT 1` no schema public, com a conexão que o request já usaria. Sem
    banco, 503 tira o pod do Service (a liveness, `/api/ocr/health`, não olha
    o banco: queda do Postgres não deve reiniciar o core)."""
    from django.db import connection

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception as exc:
        logger.warning("readiness_failed database_error=%s", type(exc).__name__)
        return JsonResponse(
            {
                "status": "not_ready",
                "service": "docuparse-backend-core",
                "database": f"{type(exc).__name__}: {str(exc)[:200]}",
            },
            status=503,
        )
    return JsonResponse(
        {"status": "ready", "service": "docuparse-backend-core", "database": "ok"}
    )


def _probe_http(url: str) -> dict:
    """Best-effort dependency probe for the diagnostics endpoint."""
    import requests

    try:
        resp = requests.get(url, timeout=3)
        return {"ok": resp.ok, "url": url, "status": resp.status_code}
    except Exception as exc:
        return {"ok": False, "url": url, "error": f"{type(exc).__name__}: {exc}"}


@require_GET
def diagnostics_view(request):
    """Dependency health for the extraction pipeline — makes silent failures visible.

    Reports DB engine + reachability of backend-ocr, which runs both the OCR and the
    LLM extraction (/api/v1/extract, since AR-50). If it is unreachable here, field
    extraction cannot complete no matter what the UI shows.
    """
    checks: dict = {}

    from django.db import connection

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        checks["database"] = {
            "ok": True,
            "engine": connection.settings_dict.get("ENGINE"),
        }
    except Exception as exc:
        checks["database"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    checks["backend_ocr"] = _probe_http(f"{settings.BACKEND_OCR_URL}/health")

    overall_ok = all(check.get("ok") for check in checks.values())
    return JsonResponse(
        {"ok": overall_ok, "checks": checks}, status=200 if overall_ok else 503
    )


def _internal_token_error(request):
    """Autoriza chamadas internas aceitando o token de serviço OU um usuário
    autenticado via JWT.

    A identidade é resolvida pela ``DocuparseAuthentication`` (default do DRF):
      - token interno  -> ``request.auth == "service_token"`` (caller serviço↔serviço)
      - JWT do usuário -> ``request.user.is_authenticated``    (caller do frontend)

    Sem ``DOCUPARSE_INTERNAL_SERVICE_TOKEN`` configurado, a chamada anônima só
    passa em ambiente declarado como dev (``INTERNAL_ENDPOINTS_OPEN_WITHOUT_TOKEN``).
    Fora de dev, ela recebe 503: falha fechada, porque o token ausente é erro de
    configuração do deploy (AR-02). Com o token configurado, a requisição sem
    nenhuma das duas credenciais válidas recebe 401.
    """
    if getattr(request, "auth", None) == "service_token":
        return None
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return None
    if not settings.DOCUPARSE_INTERNAL_SERVICE_TOKEN:
        if settings.INTERNAL_ENDPOINTS_OPEN_WITHOUT_TOKEN:
            return None
        return Response(
            {"detail": "internal service token not configured"},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return Response(
        {"detail": "invalid internal service token"},
        status=status.HTTP_401_UNAUTHORIZED,
    )


@require_GET
def list_engines_view(request):
    # Simple pass-through endpoint used by the frontend dropdown.
    try:
        client = OCRClient()
        engines = client.list_engines()
        return JsonResponse({"engines": engines})
    except Exception as exc:
        return JsonResponse({"error": str(exc)}, status=502)


@api_view(["POST"])
def classify_text_view(request):
    """Classify OCR text and return the best matching document schema_id.

    Same heuristic as the upload pipeline (`models.classifier.classify`).
    """
    text = (request.data or {}).get("text", "")
    if not text:
        return Response({"schema_id": None})
    return Response({"schema_id": classify(text)})


# Rótulos amigáveis de status mapeados para os valores reais (busca por texto).
_STATUS_LABEL_MAP: dict[str, list[str]] = {
    "aprovado": [Document.Status.APPROVED],
    "aprovados": [Document.Status.APPROVED],
    "rejeitado": [Document.Status.REJECTED],
    "rejeitados": [Document.Status.REJECTED],
    "pendente": [
        Document.Status.RECEIVED,
        Document.Status.OCR_COMPLETED,
        Document.Status.EXTRACTION_COMPLETED,
        Document.Status.VALIDATION_PENDING,
    ],
    "pendentes": [
        Document.Status.RECEIVED,
        Document.Status.OCR_COMPLETED,
        Document.Status.EXTRACTION_COMPLETED,
        Document.Status.VALIDATION_PENDING,
    ],
}


def _apply_status_filter(queryset, status_filter: str | None):
    """Filtra por `status` aceitando um único valor ou CSV (buckets por tela)."""
    if not status_filter:
        return queryset
    statuses = [s.strip() for s in status_filter.split(",") if s.strip()]
    if not statuses:
        return queryset
    if len(statuses) == 1:
        return queryset.filter(status=statuses[0])
    return queryset.filter(status__in=statuses)


def _apply_search(queryset, term: str | None):
    """Busca `icontains` em nome/status/tipo/canal e nos valores dos campos
    extraídos (`extraction_result.fields`, via cast do JSON para texto), além de
    mapear rótulos de status amigáveis (ex.: "aprovado" → APPROVED)."""
    if not term:
        return queryset
    term = term.strip()
    if not term:
        return queryset
    queryset = queryset.annotate(
        _fields_text=Cast("extraction_result__fields", output_field=TextField()),
    )
    predicate = (
        Q(original_filename__icontains=term)
        | Q(status__icontains=term)
        | Q(document_type__icontains=term)
        | Q(channel__icontains=term)
        | Q(_fields_text__icontains=term)
    )
    mapped = _STATUS_LABEL_MAP.get(term.lower())
    if mapped:
        predicate |= Q(status__in=mapped)
    return queryset.filter(predicate)


@api_view(["GET"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_permission("inbox.view")])
def documents_inbox_view(request):
    queryset = (
        Document.objects.select_related("extraction_result")
        .prefetch_related(
            Prefetch(
                "validation_decisions",
                queryset=ValidationDecision.objects.order_by("-created_at"),
                to_attr="_prefetched_decisions",
            ),
        )
        .order_by("-received_at")
    )
    queryset = _apply_status_filter(queryset, request.query_params.get("status"))
    queryset = _apply_search(queryset, request.query_params.get("search"))

    page = paginate_queryset(queryset, request)
    serialized = DocumentListSerializer(page.items, many=True).data
    return Response(page.envelope(serialized))


@api_view(["POST"])
def document_received_event_view(request):
    auth_error = _internal_token_error(request)
    if auth_error is not None:
        return auth_error
    skip_auto = request.query_params.get("skip_auto_process", "").lower() in (
        "1",
        "true",
        "yes",
    )
    try:
        # O corpo vive em `ingest_document_received`, que o replay das pendências
        # do com (`replay_pending_ingest`, AR-61) também usa.
        document = ingest_document_received(request.data, skip_auto_process=skip_auto)
    except DuplicateDocumentError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
    return Response(
        DocumentDetailSerializer(document).data, status=status.HTTP_201_CREATED
    )


@api_view(["POST"])
@parser_classes([MultiPartParser])
def document_upload_event_view(request):
    """AR-62: o com manda o evento (campo `event`, JSON) e o arquivo (`file`).

    201 quando cria, 200 quando o `document_id` já existe (nova tentativa do com),
    409 no duplicado e 400 em evento ou arquivo inconsistentes.
    """
    auth_error = _internal_token_error(request)
    if auth_error is not None:
        return auth_error
    upload = request.FILES.get("file")
    raw_event = request.data.get("event")
    if upload is None or not raw_event:
        return Response(
            {"detail": "campos 'event' e 'file' são obrigatórios"},
            status=status.HTTP_400_BAD_REQUEST,
        )
    try:
        payload = json.loads(raw_event)
    except (TypeError, ValueError):
        return Response(
            {"detail": "campo 'event' não é JSON válido"},
            status=status.HTTP_400_BAD_REQUEST,
        )
    skip_auto = request.query_params.get("skip_auto_process", "").lower() in (
        "1",
        "true",
        "yes",
    )
    try:
        document, created = ingest_document_upload(
            payload, upload.read(), skip_auto_process=skip_auto
        )
    except DuplicateDocumentError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
    except InvalidDocumentUpload as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(
        DocumentDetailSerializer(document).data,
        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
    )


@api_view(["GET"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_permission("inbox.view")])
def document_detail_view(request, document_id):
    document = get_object_or_404(
        Document.objects.select_related(
            "condominium",
            "classification__ledger_account",
            "classification__classified_by",
        ).prefetch_related("events"),
        id=document_id,
    )
    return Response(DocumentDetailSerializer(document).data)


@api_view(["DELETE"])
def document_delete_view(request, document_id):
    auth_error = _internal_token_error(request)
    if auth_error is not None:
        return auth_error
    document = get_object_or_404(Document, id=document_id)
    document.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)


# Frontend (Cloudflare Pages) and backend live on different origins, so the
# default X-Frame-Options: SAMEORIGIN would block the document <iframe> preview.
# Exempt only this file-serving endpoint so the original document can be framed.
@xframe_options_exempt
@api_view(["GET"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_permission("inbox.view")])
def document_file_view(request, document_id):
    # Dual-auth (feature 009): aceita o token interno de serviço (via
    # DocuparseAuthentication → request.auth == "service_token") OU o JWT do
    # usuário com a permissão "inbox.view" (caso da pré-visualização na UI),
    # respeitando as permissões existentes sem forçar download.
    document = get_object_or_404(Document, id=document_id)
    try:
        content = get_storage().get_bytes(document.file_uri)
    except (FileNotFoundError, ValueError) as exc:
        raise Http404("Document file not found") from exc
    return FileResponse(
        BytesIO(content),
        content_type=document.content_type or "application/octet-stream",
        filename=document.original_filename or f"{document.id}",
    )


@api_view(["POST"])
def document_reprocess_ocr_view(request, document_id):
    auth_error = _internal_token_error(request)
    if auth_error is not None:
        return auth_error
    document = get_object_or_404(Document, id=document_id)
    return _enqueue_reprocess_ocr(document)


def _job_accepted(job: ProcessingJob) -> Response:
    """202 das rotas que enfileiram (AR-31). O front ignora o corpo hoje."""
    return Response(
        {
            "job_id": job.id,
            "status": job.status,
            "step": job.step,
            "document_id": str(job.document_id),
        },
        status=status.HTTP_202_ACCEPTED,
    )


class _ReprocessConflict(Exception):
    def __init__(self, job: ProcessingJob) -> None:
        super().__init__(job.id)
        self.job = job


def _enqueue_reprocess_ocr(document) -> Response:
    """Modo fila: volta o rejeitado para RECEIVED e enfileira um OCR forçado.

    O `force` faz o worker chamar o backend-ocr mesmo com o texto já no storage, e
    passa à extração encadeada (AR-33). Com OCR ou extração
    já ativos, responde 409 e a transição é desfeita junto (rollback).
    """
    try:
        with transaction.atomic():
            existing = active_job(
                document, (ProcessingJob.Step.OCR, ProcessingJob.Step.EXTRACTION)
            )
            if existing is not None:
                raise _ReprocessConflict(existing)
            if document.status == Document.Status.REJECTED:
                document.transition_to(Document.Status.RECEIVED)
            job, created = enqueue(
                document,
                ProcessingJob.Step.OCR,
                triggered_by="reprocess_ocr",
                payload={"force": True},
            )
            if not created:
                raise _ReprocessConflict(job)
    except _ReprocessConflict as exc:
        return Response(
            {
                "detail": "Já existe um processamento em andamento para este "
                "documento — aguarde ele terminar.",
                "job_id": exc.job.id,
            },
            status=status.HTTP_409_CONFLICT,
        )
    return _job_accepted(job)


def _validation_decision_body(
    document_id, decision, notes, corrected_fields, user_id
) -> dict:
    document = Document.objects.select_related("extraction_result").get(id=document_id)
    user = get_user_model().objects.get(id=user_id)

    validation = ValidationDecision.objects.create(
        document=document,
        decided_by=user,
        decision=decision,
        corrected_fields=corrected_fields,
        notes=notes,
    )

    if corrected_fields and hasattr(document, "extraction_result"):
        document.extraction_result.requires_human_validation = False
        document.extraction_result.save(
            update_fields=["requires_human_validation", "updated_at"]
        )
        active = field_versioning.get_active_version(document)
        try:
            field_versioning.save_manual_edit(
                document,
                incoming_fields=[
                    {"name": name, "value": value}
                    for name, value in corrected_fields.items()
                ],
                base_version_number=active.version_number if active else None,
                created_by=user,
            )
        except (field_versioning.NoChangesError, field_versioning.EmptyFieldListError):
            pass  # sem alteração efetiva ou lista vazia: não cria versão

    if decision == ValidationDecision.Decision.APPROVED:
        document.transition_to(Document.Status.APPROVED)
        prepare_after_approval(document)
        # Esta aprovação pode ser a que faltava para um processo de pagamento.
        auto_confirm_payments_safely(document)
    elif decision == ValidationDecision.Decision.REJECTED:
        document.transition_to(Document.Status.REJECTED)
    else:
        document.transition_to(Document.Status.VALIDATION_PENDING)

    return {
        "validation_decision_id": str(validation.id),
        "decision": decision,
        # Motivo da rejeição (obrigatório quando decision=REJECTED, validado
        # mais acima em document_validation_view) — precisa aparecer no
        # detalhe do step "Validação" no dashboard, não só na tela de
        # validação em si.
        "notes": notes,
        "corrected_fields": corrected_fields,
    }


# max_attempts=1: gravar ValidationDecision/ExtractionFieldVersion não é
# idempotente (.create()) — repetir a tentativa duplicaria registros de
# auditoria em vez de só tentar de novo uma chamada de rede transitória.
validation_decision_task = task("validation_decision", max_attempts=1)(
    _validation_decision_body
)


@api_view(["POST"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_permission("documents.validate")])
def document_validation_view(request, document_id):
    document = get_object_or_404(
        Document.objects.select_related("extraction_result"),
        id=document_id,
    )
    decision = request.data.get("decision")
    if decision not in {
        ValidationDecision.Decision.APPROVED,
        ValidationDecision.Decision.REJECTED,
        ValidationDecision.Decision.CORRECTED,
    }:
        return Response(
            {"detail": "Invalid decision"}, status=status.HTTP_400_BAD_REQUEST
        )

    if not hasattr(document, "extraction_result") or document.extraction_result is None:
        return Response(
            {
                "detail": "Extração de campos não concluída. Execute a extração antes de aprovar ou rejeitar."
            },
            status=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )

    notes = request.data.get("notes") or ""
    if decision == ValidationDecision.Decision.REJECTED and not notes.strip():
        return Response(
            {"detail": "Motivo da rejeição é obrigatório."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    user_id = request.data.get("decided_by_id")
    if user_id:
        user = get_object_or_404(get_user_model(), id=user_id)
    else:
        User = get_user_model()
        user = User.objects.first()
        if user is None:
            user = User.objects.create_user(username="operador", password="operador")

    corrected_fields = request.data.get("corrected_fields") or {}

    # orchestration_run marca o run como FAILED sozinho se a task abaixo
    # terminar em erro (ver context.py) — não precisa de raise manual; só
    # checar result.status depois do "with" pra decidir a resposta HTTP.
    with orchestration_run(
        "document_validation", document_id=str(document_id), triggered_by=user.username
    ):
        result = validation_decision_task(
            document_id, decision, notes, corrected_fields, user.id
        )

    if result.status == "error":
        return Response(
            {"detail": f"Falha ao registrar decisão: {result.error.message}"},
            status=status.HTTP_502_BAD_GATEWAY,
        )

    validation = ValidationDecision.objects.get(
        id=result.payload["validation_decision_id"]
    )
    return Response(
        ValidationDecisionSerializer(validation).data, status=status.HTTP_201_CREATED
    )


def _resolve_request_user(request):
    """Usuário autenticado, ou fallback por `edited_by_id` (chamadas service token)."""
    if getattr(request.user, "is_authenticated", False):
        return request.user
    user_id = request.data.get("edited_by_id")
    if user_id:
        return get_object_or_404(get_user_model(), id=user_id)
    return None


@api_view(["PUT"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_permission("documents.validate")])
def document_save_fields_view(request, document_id):
    """Salva edições/remoções/adições como nova versão ativa MANUAL_EDIT (US1/US2)."""
    document = get_object_or_404(
        Document.objects.select_related("extraction_result"), id=document_id
    )
    # Mesma trava da conta e do condomínio: rejeitado ou já no ERP não muda mais.
    if not corrections_allowed(document):
        return Response(
            {
                "detail": "O documento já foi rejeitado ou enviado ao ERP e não aceita mais alterações de campos.",
                "code": "document_locked",
            },
            status=status.HTTP_409_CONFLICT,
        )

    incoming_fields = request.data.get("fields")
    if not isinstance(incoming_fields, list):
        return Response(
            {"detail": "O campo 'fields' deve ser uma lista."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    base_version_number = request.data.get("base_version_number")

    try:
        version = field_versioning.save_manual_edit(
            document,
            incoming_fields=incoming_fields,
            base_version_number=base_version_number,
            created_by=_resolve_request_user(request),
        )
    except field_versioning.VersionConflictError as exc:
        return Response(
            {
                "detail": "A lista de campos foi atualizada por outro processo. Recarregue a versão ativa antes de salvar.",
                "active_version_number": exc.active_version_number,
            },
            status=status.HTTP_409_CONFLICT,
        )
    except field_versioning.EmptyFieldListError:
        return Response(
            {"detail": "Não é possível salvar uma lista de campos vazia."},
            status=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    except field_versioning.NoChangesError:
        return Response(
            {"detail": "Nenhuma alteração a salvar."},
            status=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )

    return Response(
        ExtractionFieldVersionSerializer(version).data, status=status.HTTP_201_CREATED
    )


@api_view(["GET"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_permission("documents.validate")])
def document_field_versions_view(request, document_id):
    """Histórico somente leitura de versões da lista de campos (US3)."""
    document = get_object_or_404(Document, id=document_id)
    versions = document.field_versions.select_related(
        "previous_version", "created_by"
    ).order_by("-version_number")
    active = versions.filter(is_active=True).first()
    data = ExtractionFieldVersionSerializer(versions, many=True).data
    return Response(
        {
            "results": data,
            "count": len(data),
            "active_version_number": active.version_number if active else None,
        }
    )


@api_view(["POST"])
def document_langextract_view(request, document_id):
    """Run on-demand LLM field extraction for a document using a chosen SchemaConfig."""
    auth_error = _internal_token_error(request)
    if auth_error is not None:
        return auth_error

    schema_config_id = request.data.get("schema_config_id")
    if not schema_config_id:
        return Response(
            {"detail": "schema_config_id is required"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    document = get_object_or_404(Document, id=document_id)
    schema_config = get_object_or_404(SchemaConfig, id=schema_config_id)

    if not document.raw_text_uri:
        return Response(
            {"detail": "Documento sem texto bruto disponivel. Execute o OCR primeiro."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    storage = get_storage()
    try:
        payload = json.loads(storage.get_bytes(document.raw_text_uri).decode("utf-8"))
    except Exception as exc:
        return Response(
            {"detail": f"Erro ao ler texto bruto: {exc}"},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    raw_text = str(payload.get("raw_text") or "")
    if not raw_text.strip():
        return Response(
            {"detail": "Texto bruto do documento esta vazio."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    definition = schema_config.definition
    if not definition or not isinstance(definition, dict):
        return Response(
            {"detail": "SchemaConfig nao possui definicao valida."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Inject schema_id/version from the model so llm_extractor can identify the schema.
    # The definition JSON (built by buildLangExtractDefinition in the frontend) does not
    # include these — they live as top-level model fields, not inside definition.
    definition = {
        **definition,
        "schema_id": schema_config.schema_id,
        "version": schema_config.version,
    }

    try:
        client = LangExtractClient()
        result = client.extract_with_schema(
            raw_text=raw_text,
            schema_definition=definition,
            layout=document.layout or "generic",
            document_type=str(document.content_type or "unknown"),
            metadata=extraction_metadata(document),
        )
    except Exception as exc:
        return Response(
            {"detail": f"Falha na extracao LangExtract: {exc}"},
            status=status.HTTP_502_BAD_GATEWAY,
        )

    result_fields = result.get("fields") or {}
    result_confidence = result.get("confidence") or 0.0
    source_type = field_versioning.initial_or_reprocess_source(document)
    ExtractionResult.objects.update_or_create(
        document=document,
        defaults={
            "schema_id": result.get("schema_id") or schema_config.schema_id,
            "schema_version": result.get("schema_version") or schema_config.version,
            "fields": result_fields,
            "confidence": result_confidence,
            "requires_human_validation": result.get("requires_human_validation", True),
        },
    )
    field_versioning.create_version(
        document,
        fields=result_fields,
        source_type=source_type,
        confidence=result_confidence,
    )
    if document.status not in (
        Document.Status.VALIDATION_PENDING,
        Document.Status.APPROVED,
        Document.Status.REJECTED,
    ):
        document.transition_to(Document.Status.EXTRACTION_COMPLETED)

    return Response(result)


# NOTE: schema-configs / layout-configs endpoints movidos para o app `catalog`
# (spec 018) — catálogo global, escrita restrita a `tenants.manage`.


@api_view(["GET", "PATCH"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_permission("models.edit")])
def integration_settings_view(request):
    config, _ = IntegrationSettings.objects.get_or_create(
        id=SETTINGS_SINGLETON_ID,
        defaults={
            "approved_export_dir": settings.DOCUPARSE_APPROVED_EXPORT_DIR,
        },
    )
    if request.method == "GET":
        return Response(IntegrationSettingsSerializer(config).data)

    serializer = IntegrationSettingsSerializer(config, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    if (
        serializer.validated_data.get("superlogica_mode")
        == IntegrationSettings.SuperlogicaMode.LIVE
        and not config.superlogica_live_enabled
    ):
        return Response(
            {"detail": "O envio real não está habilitado para este cliente."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    for field in (
        "approved_export_enabled",
        "approved_export_dir",
        "approved_export_format",
        "superlogica_base_url",
        "superlogica_mode",
        "superlogica_dry_run",
        "administrator_cnpj",
    ):
        if field in serializer.validated_data:
            setattr(config, field, serializer.validated_data[field])
    data = serializer.validated_data
    if "superlogica_app_token" in data:
        try:
            save_superlogica_tokens(
                config, data["superlogica_app_token"], data["superlogica_access_token"]
            )
        except CredentialsError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    config.save(
        update_fields=[
            "approved_export_enabled",
            "approved_export_dir",
            "approved_export_format",
            "superlogica_base_url",
            "superlogica_mode",
            "superlogica_dry_run",
            "administrator_cnpj",
            "superlogica_app_token_enc",
            "superlogica_access_token_enc",
            "updated_at",
        ]
    )
    return Response(IntegrationSettingsSerializer(config).data)


@api_view(["GET", "PATCH"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_permission_by_method("inbox.view", "documents.validate")])
def approval_settings_view(request):
    """Aprovação automática do tenant. Muda quem pode aprovar documentos.

    Vale para os documentos e processos que chegarem depois: ligar a opção não
    aprova o que já está esperando na fila.
    """
    config = current_approval_settings()
    if request.method == "GET":
        return Response(ApprovalSettingsSerializer(config).data)

    serializer = ApprovalSettingsSerializer(config, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    serializer.save()
    return Response(ApprovalSettingsSerializer(config).data)


@api_view(["GET", "PATCH"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_permission("models.edit")])
def ocr_settings_view(request):
    config, _ = OCRSettings.objects.get_or_create(id=SETTINGS_SINGLETON_ID)
    if request.method == "GET":
        return Response(OCRSettingsSerializer(config).data)

    serializer = OCRSettingsSerializer(config, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    for field in (
        "digital_pdf_engine",
        "scanned_image_engine",
        "handwritten_engine",
        "technical_fallback_engine",
        "openrouter_model",
        "openrouter_fallback_model",
        "timeout_seconds",
        "retry_empty_text_enabled",
        "digital_pdf_min_text_blocks",
    ):
        if field in serializer.validated_data:
            setattr(config, field, serializer.validated_data[field])
    config.save(
        update_fields=[
            "digital_pdf_engine",
            "scanned_image_engine",
            "handwritten_engine",
            "technical_fallback_engine",
            "openrouter_model",
            "openrouter_fallback_model",
            "timeout_seconds",
            "retry_empty_text_enabled",
            "digital_pdf_min_text_blocks",
            "updated_at",
        ]
    )
    return Response(OCRSettingsSerializer(config).data)


@api_view(["GET", "PATCH"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_permission("models.edit")])
def email_settings_view(request):
    config, _ = EmailSettings.objects.get_or_create(id=SETTINGS_SINGLETON_ID)
    if request.method == "GET":
        return Response(EmailSettingsSerializer(config).data)

    serializer = EmailSettingsSerializer(config, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    for field in (
        "provider",
        "inbox_folder",
        "imap_host",
        "imap_port",
        "username",
        "webhook_url",
        "accepted_content_types",
        "max_attachment_mb",
        "blocked_senders",
        "is_active",
    ):
        if field in serializer.validated_data:
            setattr(config, field, serializer.validated_data[field])
    config.save(
        update_fields=[
            "provider",
            "inbox_folder",
            "imap_host",
            "imap_port",
            "username",
            "webhook_url",
            "accepted_content_types",
            "max_attachment_mb",
            "blocked_senders",
            "is_active",
            "updated_at",
        ]
    )
    return Response(EmailSettingsSerializer(config).data)


@api_view(["GET"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_any_permission("inbox.view", "operations.access")])
def processes_dashboard_view(request):
    queryset = Document.objects.all()
    queryset = _apply_status_filter(queryset, request.query_params.get("status"))
    queryset = _apply_search(queryset, request.query_params.get("search"))

    # "fail"/"pending"/"completed", "stage" e "status_group" são derivados de
    # TaskExecution / status "de negócio", não de um campo direto de Document —
    # não dá pra aplicar como .filter() simples no queryset. Resolve os IDs que
    # batem ANTES de paginar (senão count/total_pages ficariam errados),
    # reaproveitando a mesma agregação em Python já usada pra has_error —
    # aceitável na escala de uma POC, não pensado pra milhões de documentos.
    filter_value = request.query_params.get("filter")
    stage_value = request.query_params.get("stage")
    # `status_group` aceita CSV (ex.: "erro,aguardando_validacao") — os chips de
    # filtro da Visão Geral de Processos são multi-seleção.
    status_group_value = request.query_params.get("status_group")
    status_groups = [
        g.strip() for g in (status_group_value or "").split(",") if g.strip()
    ]
    if filter_value or stage_value or status_groups:
        candidate_ids = list(queryset.values_list("id", flat=True))
        if filter_value:
            if filter_value not in PROCESS_FILTERS:
                return Response(
                    {"detail": f"filter inválido: {filter_value!r}"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            matching = document_ids_matching_filter(candidate_ids, filter_value)
            candidate_ids = [i for i in candidate_ids if i in matching]
        if stage_value:
            if stage_value not in STAGE_KEYS:
                return Response(
                    {"detail": f"stage inválido: {stage_value!r}"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            matching = document_ids_matching_stage(candidate_ids, stage_value)
            candidate_ids = [i for i in candidate_ids if i in matching]
        if status_groups:
            invalid = set(status_groups) - STATUS_GROUP_KEYS
            if invalid:
                return Response(
                    {"detail": f"status_group inválido: {sorted(invalid)}"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            matching = document_ids_matching_status_group(candidate_ids, status_groups)
            candidate_ids = [i for i in candidate_ids if i in matching]
        queryset = queryset.filter(id__in=candidate_ids)

    # `?ordering=<campo>` (prefixo `-` = descendente) — colunas clicáveis da
    # tabela de Processos. Aplicado por último: precisa ser o ORDER BY que
    # sobrevive até o slice de paginação abaixo.
    ordering_param = request.query_params.get("ordering")
    try:
        queryset = apply_ordering(queryset, ordering_param)
    except ValueError:
        return Response(
            {
                "detail": f"ordering inválido: {ordering_param!r} "
                f"(válidos: {sorted(ORDERING_FIELDS)}, com prefixo '-' opcional)"
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    page = paginate_queryset(queryset, request)
    document_ids = [document.id for document in page.items]
    error_ids = document_ids_with_error(document_ids)
    stage_by_document = current_stage_by_document(document_ids)
    last_status_change = last_status_change_by_document(page.items)
    payment_refs = payment_process_refs(document_ids)
    erp_states = erp_states_for(document_ids)
    serialized = ProcessSummarySerializer(
        page.items,
        many=True,
        context={
            "document_ids_with_error": error_ids,
            "stage_by_document": stage_by_document,
            "last_status_change_by_document": last_status_change,
            "payment_process_refs": payment_refs,
            "erp_state_by_document": erp_states,
        },
    ).data
    return Response(page.envelope(serialized))


@api_view(["GET"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_any_permission("inbox.view", "operations.access")])
def process_stats_view(request):
    return Response(build_process_stats())


@api_view(["GET"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_any_permission("inbox.view", "operations.access")])
def document_pipeline_view(request, document_id):
    document = get_object_or_404(Document, id=document_id)
    return Response(build_pipeline_detail(document))


@api_view(["POST"])
@authentication_classes([DocuparseAuthentication])
@permission_classes([require_permission("operations.access")])
def document_retry_step_view(request, document_id, step):
    get_object_or_404(Document, id=document_id)
    try:
        job = enqueue_retry_step(document_id, step, triggered_by=request.user.username)
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except RetryAlreadyRunningError as exc:
        body = {"detail": str(exc)}
        if exc.job_id is not None:
            body["job_id"] = exc.job_id
        return Response(body, status=status.HTTP_409_CONFLICT)
    return _job_accepted(job)
