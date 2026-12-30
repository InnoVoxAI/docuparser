from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

# Fixed UUID used as the singleton pk for per-schema settings models (IntegrationSettings,
# OCRSettings, EmailSettings). Each tenant schema has exactly one row with this id.
SETTINGS_SINGLETON_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


class DocumentStatusChanged(Exception):
    """O status do documento não é o que quem ia gravar esperava (AR-33).

    Ex.: alguém aprovou ou rejeitou o documento enquanto o OCR ou a extração da
    fila rodava. O worker termina o job como `cancelled`, sem sobrescrever.
    """

    def __init__(self, document_id, current: str, expected) -> None:
        self.document_id = document_id
        self.current = current
        self.expected = tuple(sorted(expected))
        super().__init__(
            f"Documento {document_id} está em {current}; esperado um de "
            f"{', '.join(self.expected)}"
        )


def default_openrouter_fallback_model() -> str:
    return settings.OPENROUTER_FALLBACK_MODEL


def default_email_webhook_url() -> str:
    return settings.EMAIL_WEBHOOK_URL


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Document(TimeStampedModel):
    class Status(models.TextChoices):
        RECEIVED = "RECEIVED", "Received"
        OCR_COMPLETED = "OCR_COMPLETED", "OCR completed"
        OCR_FAILED = "OCR_FAILED", "OCR failed"
        LAYOUT_CLASSIFIED = "LAYOUT_CLASSIFIED", "Layout classified"
        EXTRACTION_COMPLETED = "EXTRACTION_COMPLETED", "Extraction completed"
        VALIDATION_PENDING = "VALIDATION_PENDING", "Validation pending"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"
        ERP_INTEGRATION_REQUESTED = (
            "ERP_INTEGRATION_REQUESTED",
            "ERP integration requested",
        )
        ERP_SENT = "ERP_SENT", "ERP sent"
        ERP_FAILED = "ERP_FAILED", "ERP failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(
        max_length=64, choices=Status.choices, default=Status.RECEIVED
    )
    channel = models.CharField(max_length=32)
    file_uri = models.CharField(max_length=1024)
    raw_text_uri = models.CharField(max_length=1024, blank=True)
    original_filename = models.CharField(max_length=255, blank=True)
    content_type = models.CharField(max_length=128, blank=True)
    size_bytes = models.PositiveBigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True, db_index=True)
    document_type = models.CharField(max_length=64, blank=True)
    layout = models.CharField(max_length=128, blank=True)
    correlation_id = models.UUIDField(default=uuid.uuid4, db_index=True)
    # Documentos do mesmo e-mail ou da mesma conversa de WhatsApp compartilham o
    # valor; vazio quando o canal não identifica origem (upload manual).
    source_thread_id = models.CharField(
        max_length=255, blank=True, default="", db_index=True
    )
    received_at = models.DateTimeField(default=timezone.now)
    metadata = models.JSONField(default=dict, blank=True)
    # Condomínio ao qual o documento pertence; define o plano de contas usado
    # na classificação. Nulo até ser identificado (automática ou manualmente).
    condominium = models.ForeignKey(
        "condominiums.Condominium",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="documents",
    )

    class Meta:
        indexes = [
            models.Index(fields=["status"]),
            models.Index(fields=["received_at"]),
        ]

    def transition_to(self, status: str) -> None:
        self.status = status
        self.save(update_fields=["status", "updated_at"])

    def lock_expecting(self, expected_from) -> str:
        """Trava a linha (`select_for_update`) e confere o status atual.

        Levanta `DocumentStatusChanged` se ele não estiver em `expected_from`
        (um status ou uma coleção). Precisa de uma transação aberta: a trava vale
        até o commit dela. Atualiza `self.status` e devolve o status lido.
        """
        expected = (
            {expected_from} if isinstance(expected_from, str) else set(expected_from)
        )
        current = (
            type(self)
            .objects.select_for_update()
            .values_list("status", flat=True)
            .get(pk=self.pk)
        )
        if current not in expected:
            raise DocumentStatusChanged(self.pk, current, expected)
        self.status = current
        return current

    def transition_locked(self, expected_from, status: str) -> None:
        """`transition_to` com trava: só passa para `status` se o status atual
        estiver em `expected_from`; senão, levanta `DocumentStatusChanged` sem
        gravar nada. Usada pelo worker da fila (AR-33)."""
        with transaction.atomic():
            self.lock_expecting(expected_from)
            self.transition_to(status)


class PaymentProcess(TimeStampedModel):
    """Processo de pagamento: uma nota fiscal e os boletos que a pagam.

    Nasce `PENDING` (sugerido pelo matching ou montado à mão) e só vira processo de
    pagamento depois que um operador o confirma. Uma nota tem no máximo um processo
    pendente e um confirmado; os boletos que chegam depois entram no pendente e são
    incorporados ao confirmado quando o operador os aprova. Um documento sem processo
    segue como documento avulso.
    """

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        CONFIRMED = "CONFIRMED", "Confirmed"
        REJECTED = "REJECTED", "Rejected"

    class Origin(models.TextChoices):
        AUTOMATIC = "AUTOMATIC", "Automatic"
        MANUAL = "MANUAL", "Manual"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    invoice = models.ForeignKey(
        "Document",
        on_delete=models.CASCADE,
        related_name="payment_processes_as_invoice",
    )
    boletos = models.ManyToManyField(
        "Document", related_name="payment_processes_as_boleto", blank=True
    )
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PENDING
    )
    origin = models.CharField(
        max_length=16, choices=Origin.choices, default=Origin.AUTOMATIC
    )
    # Quem aprovou ou rejeitou e quando; vazios enquanto pendente.
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="payment_process_decisions",
    )
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status"])]
        constraints = [
            models.UniqueConstraint(
                fields=["invoice"],
                condition=models.Q(status="PENDING"),
                name="unique_pending_payment_process_per_invoice",
            ),
            models.UniqueConstraint(
                fields=["invoice"],
                condition=models.Q(status="CONFIRMED"),
                name="unique_confirmed_payment_process_per_invoice",
            ),
        ]


class DocumentEvent(TimeStampedModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event_id = models.UUIDField(unique=True)
    document = models.ForeignKey(
        Document, on_delete=models.CASCADE, related_name="events", null=True, blank=True
    )
    event_type = models.CharField(max_length=128, db_index=True)
    event_version = models.CharField(max_length=16, default="v1")
    correlation_id = models.UUIDField(db_index=True)
    source = models.CharField(max_length=128)
    occurred_at = models.DateTimeField()
    payload = models.JSONField()

    class Meta:
        indexes = [
            models.Index(fields=["event_type"]),
            models.Index(fields=["document", "occurred_at"]),
        ]


class ExtractionResult(TimeStampedModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.OneToOneField(
        Document, on_delete=models.CASCADE, related_name="extraction_result"
    )
    schema_id = models.CharField(max_length=128)
    schema_version = models.CharField(max_length=32)
    fields = models.JSONField(default=dict)
    confidence = models.FloatField(default=0.0)
    requires_human_validation = models.BooleanField(default=True)


class ExtractionFieldVersion(TimeStampedModel):
    """Immutable snapshot of extracted fields.

    A new version is created on each extraction, reprocessing, or manual edit.
    At most one version per document is active (the most recent).
    """

    class SourceType(models.TextChoices):
        INITIAL_EXTRACTION = "INITIAL_EXTRACTION", "Initial extraction"
        PROCESSING = "PROCESSING", "Processing"
        REPROCESSING = "REPROCESSING", "Reprocessing"
        MANUAL_EDIT = "MANUAL_EDIT", "Manual edit"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(
        Document, on_delete=models.CASCADE, related_name="field_versions"
    )
    version_number = models.PositiveIntegerField()
    source_type = models.CharField(max_length=32, choices=SourceType.choices)
    fields = models.JSONField(default=dict)
    confidence = models.FloatField(default=0.0)
    previous_version = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="next_versions",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="extraction_field_versions",
    )
    is_active = models.BooleanField(default=False)

    class Meta:
        ordering = ["-version_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["document", "version_number"],
                name="unique_field_version_per_document",
            ),
            models.UniqueConstraint(
                fields=["document"],
                condition=models.Q(is_active=True),
                name="unique_active_field_version_per_document",
            ),
        ]
        indexes = [
            models.Index(fields=["document", "version_number"]),
            models.Index(fields=["document", "is_active"]),
        ]

    def __str__(self) -> str:
        return f"{self.document_id} v{self.version_number} ({self.source_type})"


class ValidationDecision(TimeStampedModel):
    class Decision(models.TextChoices):
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        CORRECTED = "corrected", "Corrected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(
        Document, on_delete=models.CASCADE, related_name="validation_decisions"
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="validation_decisions",
    )
    decision = models.CharField(max_length=32, choices=Decision.choices)
    corrected_fields = models.JSONField(default=dict, blank=True)
    notes = models.TextField(blank=True)


class ERPIntegrationAttempt(TimeStampedModel):
    class Status(models.TextChoices):
        # Aprovado, mas o analista ainda não confirmou o envio (modos sandbox e live).
        PENDING_CONFIRMATION = "pending_confirmation", "Pending confirmation"
        REQUESTED = "requested", "Requested"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        # Dry-run: o payload foi montado e validado, nada foi enviado.
        DRY_RUN = "dry_run", "Dry run"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    document = models.ForeignKey(
        Document, on_delete=models.CASCADE, related_name="erp_attempts"
    )
    connector = models.CharField(max_length=128)
    status = models.CharField(
        max_length=32, choices=Status.choices, default=Status.REQUESTED
    )
    idempotency_key = models.CharField(max_length=255, unique=True)
    request_payload = models.JSONField(default=dict)
    response_payload = models.JSONField(default=dict, blank=True)
    external_id = models.CharField(max_length=255, blank=True)
    retry_count = models.PositiveIntegerField(default=0)
    # Antes disso o reenvio manual é recusado (espera crescente entre tentativas).
    next_retry_at = models.DateTimeField(null=True, blank=True)


class IntegrationSettings(TimeStampedModel):
    class ExportFormat(models.TextChoices):
        JSON = "json", "JSON"
        JSONL = "jsonl", "JSONL"

    class SuperlogicaMode(models.TextChoices):
        DISABLED = "disabled", "Disabled"
        MOCK = "mock", "Mock"
        SANDBOX = "sandbox", "Sandbox"
        LIVE = "live", "Live"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    approved_export_enabled = models.BooleanField(default=True)
    approved_export_dir = models.CharField(max_length=1024, blank=True)
    approved_export_format = models.CharField(
        max_length=16, choices=ExportFormat.choices, default=ExportFormat.JSON
    )
    superlogica_base_url = models.URLField(blank=True)
    superlogica_mode = models.CharField(
        max_length=32, choices=SuperlogicaMode.choices, default=SuperlogicaMode.DISABLED
    )
    # Tokens do Superlógica cifrados (ver erp_import.credentials); nunca saem pela API.
    superlogica_app_token_enc = models.TextField(blank=True, default="")
    superlogica_access_token_enc = models.TextField(blank=True, default="")
    # CNPJ da administradora, sem pontuação: nunca identifica um condomínio.
    administrator_cnpj = models.CharField(max_length=14, blank=True, default="")
    # Escrita no ERP. O padrão é o mais seguro: monta e valida, mas não envia.
    superlogica_dry_run = models.BooleanField(default=True)
    # Habilitação do envio real, por tenant. Só muda pelo comando `erp_live_writes`,
    # nunca pela API de configurações.
    superlogica_live_enabled = models.BooleanField(default=False)


# Confiança mínima (0-1) para a aprovação automática de um documento.
AUTO_APPROVAL_MIN_CONFIDENCE = 0.9


class ApprovalSettings(TimeStampedModel):
    """Aprovação automática, por tenant. Desligada por padrão.

    Ligada, os documentos que terminam a extração com confiança de pelo menos
    `AUTO_APPROVAL_MIN_CONFIDENCE` são aprovados sem o operador, e os processos
    de pagamento sugeridos pelo matching são confirmados quando a nota e todos os
    boletos já estão aprovados e passam pelo mesmo critério.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    auto_approve_documents = models.BooleanField(default=False)
    auto_approve_payments = models.BooleanField(default=False)


class OCRSettings(TimeStampedModel):
    class Engine(models.TextChoices):
        DOCLING = "docling", "Docling"
        OPENROUTER = "openrouter", "OpenRouter"
        TESSERACT = "tesseract", "Tesseract"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    digital_pdf_engine = models.CharField(
        max_length=32, choices=Engine.choices, default=Engine.DOCLING
    )
    scanned_image_engine = models.CharField(
        max_length=32, choices=Engine.choices, default=Engine.OPENROUTER
    )
    handwritten_engine = models.CharField(
        max_length=32, choices=Engine.choices, default=Engine.OPENROUTER
    )
    technical_fallback_engine = models.CharField(
        max_length=32, choices=Engine.choices, default=Engine.TESSERACT
    )
    openrouter_model = models.CharField(max_length=255, blank=True)
    openrouter_fallback_model = models.CharField(
        max_length=255, default=default_openrouter_fallback_model
    )
    timeout_seconds = models.PositiveIntegerField(default=120)
    retry_empty_text_enabled = models.BooleanField(default=True)
    digital_pdf_min_text_blocks = models.PositiveIntegerField(default=5)


class EmailSettings(TimeStampedModel):
    class Provider(models.TextChoices):
        IMAP = "imap", "IMAP"
        WEBHOOK = "webhook", "Webhook"
        MANUAL_TEST = "manual_test", "Manual test"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    provider = models.CharField(
        max_length=32, choices=Provider.choices, default=Provider.IMAP
    )
    inbox_folder = models.CharField(max_length=255, default="INBOX")
    imap_host = models.CharField(max_length=255, blank=True)
    imap_port = models.PositiveIntegerField(default=993)
    username = models.CharField(max_length=255, blank=True)
    webhook_url = models.CharField(max_length=1024, default=default_email_webhook_url)
    accepted_content_types = models.CharField(
        max_length=1024,
        default="application/pdf,image/jpeg,image/png,image/tiff,image/webp",
    )
    max_attachment_mb = models.PositiveIntegerField(default=20)
    blocked_senders = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)


# SchemaConfig / LayoutConfig foram movidos para o app `catalog` (SHARED_APPS,
# schema `public`) — catálogo global de tipos de documento. Ver spec 018.
# As tabelas legadas por-tenant são removidas em
# `documents/0015_drop_catalog_models` (com guarda de divergência).
