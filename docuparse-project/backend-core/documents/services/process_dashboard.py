from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.db.models import (
    Avg,
    Case,
    Count,
    DateTimeField,
    Exists,
    F,
    IntegerField,
    OuterRef,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce
from django.utils import timezone
from orchestrator.models import TaskExecution

from documents.models import Document
from documents.services.erp_check import (
    AWAITING_PAYMENT,
    COMPLIANT,
    NON_COMPLIANT,
    NOT_APPLICABLE,
    check_document,
)

STEP_ORDER = ["ocr", "extraction", "validation_decision"]
STEP_LABELS = {
    "ocr": "OCR",
    "extraction": "Extração",
    "validation_decision": "Validação",
}
# "register" é a caixa estática (sempre alcançada, nunca tem TaskExecution
# própria) — incluída aqui pro filtro "by stage" poder selecionar documentos
# que ainda não passaram por nenhuma task de verdade.
STAGE_KEYS = ["register", *STEP_ORDER]
# Validação é uma decisão humana (tela de Validação já existente), não uma
# falha transitória pra "tentar de novo" — só ocr/extraction são retryable.
RETRYABLE_STEPS = {"ocr", "extraction"}

# Buckets do filtro "fail | pending | completed" da sidebar — reaproveita a
# mesma noção de "pendente" já usada em _STATUS_LABEL_MAP (views.py), pra não
# ter duas definições divergentes do que conta como "ainda em andamento".
PENDING_DOCUMENT_STATUSES = [
    Document.Status.RECEIVED,
    Document.Status.OCR_COMPLETED,
    Document.Status.EXTRACTION_COMPLETED,
    Document.Status.VALIDATION_PENDING,
]
# "Completed" = a revisão humana terminou (aprovada ou rejeitada) — inclui os
# status pós-aprovação (nos modos `mock` e `disabled` aprovar já dispara a
# integração ERP; em `sandbox` e `live` o documento fica em APPROVED até o
# analista confirmar o envio; ver documents.services.erp_flow). Um documento
# rejeitado não está mais
# "em andamento", mesmo sem nenhuma falha de execução (por isso "completed"
# e "fail" não são mutuamente exclusivos: um retry que falhou num doc já
# aprovado ainda conta pra "fail"; uma falha seguida de retry que deu certo
# não conta, AR-97).
COMPLETED_DOCUMENT_STATUSES = [
    Document.Status.APPROVED,
    Document.Status.REJECTED,
    Document.Status.ERP_INTEGRATION_REQUESTED,
    Document.Status.ERP_SENT,
    Document.Status.ERP_FAILED,
]

PROCESS_FILTERS = {"fail", "pending", "completed"}

# --- Status "de negócio" ----------------------------------------------------
# A tela de Visão Geral de Processos é usada por analistas de negócio, não por
# desenvolvedores: em vez de expor os ~11 valores técnicos de Document.Status,
# eles são reduzidos a 4 rótulos que descrevem *onde o processo está parado*.
# "Classificação" acontece DEPOIS da validação humana e segue fora da
# plataforma — por isso não existe um estado "Concluído" aqui.
STATUS_GROUP_LABELS = {
    "erro": "Erro",
    "aguardando_validacao": "Aguardando validação",
    "aguardando_classificacao": "Aguardando classificação",
    "em_fila": "Em Fila",
}
STATUS_GROUP_KEYS = set(STATUS_GROUP_LABELS)

# Estados pós-validação: o documento foi aprovado e agora está em (ou
# aguardando) a etapa de classificação/integração que corre fora daqui.
_CLASSIFICATION_STATUSES = {
    Document.Status.APPROVED,
    Document.Status.ERP_INTEGRATION_REQUESTED,
    Document.Status.ERP_SENT,
    Document.Status.ERP_FAILED,
}

# --- Ordenação da tabela de Processos ---------------------------------------
# Mesma ordem visual de STATUS_GROUP_ORDER no frontend (types.ts) — não é a
# mesma regra que business_status_group() (aquela decide em Python sobre um
# documento já carregado; esta vira SQL via Case/When pra ordenar no banco
# ANTES de paginar), mas usa as mesmas constantes (_CLASSIFICATION_STATUSES,
# VALIDATION_PENDING) pra não divergir da lógica de negócio.
STATUS_GROUP_RANK = {
    "em_fila": 0,
    "aguardando_validacao": 1,
    "aguardando_classificacao": 2,
    "erro": 3,
}

# Nome do param (`?ordering=`) -> nome do campo/annotation anotado no queryset.
# Espelha os campos que a tabela do frontend já mostra (ProcessSummary), pra
# "ordene pela coluna X" ser literal.
ORDERING_FIELDS = {
    "original_filename": "original_filename",
    "status_label": "_status_rank",
    "last_status_change_at": "_last_status_change_at",
}


def annotate_ordering_fields(queryset):
    """Adiciona ao queryset as colunas calculadas usadas por `apply_ordering`:
    `_last_status_change_at` (mesma regra de `last_status_change_by_document`,
    expressa como subquery pra funcionar corretamente com LIMIT/OFFSET — sem
    isso, ordenar por "Última atualização" exigiria carregar a tabela inteira
    em Python antes de paginar) e `_status_rank` (posição do status "de
    negócio", ver STATUS_GROUP_RANK). Só é chamada quando `?ordering=` pede
    uma dessas duas colunas — `original_filename` ordena direto, sem
    annotation."""
    latest_task_at = (
        TaskExecution.objects.filter(orchestration_run__document_id=OuterRef("pk"))
        .order_by("-created_at")
        .values("created_at")[:1]
    )
    has_error_for_sort = Exists(
        unresolved_error_executions().filter(
            orchestration_run__document_id=OuterRef("pk")
        )
    )
    return queryset.annotate(
        _last_status_change_at=Coalesce(
            Subquery(latest_task_at, output_field=DateTimeField()),
            F("received_at"),
            output_field=DateTimeField(),
        ),
        _has_error_for_sort=has_error_for_sort,
    ).annotate(
        _status_rank=Case(
            When(_has_error_for_sort=True, then=Value(STATUS_GROUP_RANK["erro"])),
            When(
                status=Document.Status.VALIDATION_PENDING,
                then=Value(STATUS_GROUP_RANK["aguardando_validacao"]),
            ),
            When(
                status__in=list(_CLASSIFICATION_STATUSES),
                then=Value(STATUS_GROUP_RANK["aguardando_classificacao"]),
            ),
            default=Value(STATUS_GROUP_RANK["em_fila"]),
            output_field=IntegerField(),
        )
    )


def apply_ordering(queryset, ordering_param: str | None):
    """Aplica `?ordering=<campo>` (prefixo `-` = descendente) ao queryset da
    tabela de Processos. `None`/vazio mantém o default (`-received_at`, mais
    recentes primeiro). Levanta `ValueError` se o campo não for um dos
    ORDERING_FIELDS — quem chama decide o 400."""
    if not ordering_param:
        return queryset.order_by("-received_at")

    descending = ordering_param.startswith("-")
    field = ordering_param[1:] if descending else ordering_param
    if field not in ORDERING_FIELDS:
        raise ValueError(field)

    annotated_field = ORDERING_FIELDS[field]
    if annotated_field.startswith("_"):
        queryset = annotate_ordering_fields(queryset)
    ordering = f"-{annotated_field}" if descending else annotated_field
    # Desempate estável por received_at (mais recente primeiro) — várias linhas
    # podem empatar em status_rank/last_status_change_at (ex.: vários "Em Fila").
    return queryset.order_by(ordering, "-received_at")


# Quando um step não tem TaskExecution registrada (pipeline que não passa pelo
# orquestrador da POC, dados legados, reprocessamento fora do fluxo...), o
# `status` do documento ainda diz até onde ele avançou. Sem esse fallback, um
# documento já em VALIDATION_PENDING aparecia com "Em fila / Ingestão" ainda
# pendentes no breakdown, contradizendo o rótulo "Aguardando validação".
_STEPS_DONE_BY_STATUS: dict[str, set[str]] = {
    Document.Status.RECEIVED: set(),
    Document.Status.OCR_FAILED: set(),
    Document.Status.OCR_COMPLETED: {"ocr"},
    Document.Status.LAYOUT_CLASSIFIED: {"ocr"},
    Document.Status.EXTRACTION_COMPLETED: {"ocr", "extraction"},
    Document.Status.VALIDATION_PENDING: {"ocr", "extraction"},
    Document.Status.APPROVED: {"ocr", "extraction", "validation_decision"},
    Document.Status.REJECTED: {"ocr", "extraction"},
    Document.Status.ERP_INTEGRATION_REQUESTED: {
        "ocr",
        "extraction",
        "validation_decision",
    },
    Document.Status.ERP_SENT: {"ocr", "extraction", "validation_decision"},
    Document.Status.ERP_FAILED: {"ocr", "extraction", "validation_decision"},
}


def business_status_group(status: str, has_error: bool) -> str:
    """Reduz Document.Status (+ presença de falha de execução) a uma das 4
    chaves de STATUS_GROUP_LABELS. `has_error` vence tudo: uma etapa cuja
    última execução é ERROR joga o processo pra "erro" independentemente do
    status (falha já superada por nova tentativa não conta, AR-97)."""
    if has_error:
        return "erro"
    if status == Document.Status.VALIDATION_PENDING:
        return "aguardando_validacao"
    if status in _CLASSIFICATION_STATUSES:
        return "aguardando_classificacao"
    # RECEIVED / OCR_* / LAYOUT_CLASSIFIED / EXTRACTION_COMPLETED / REJECTED:
    # ainda não chegou numa etapa que exige ação — segue "na fila".
    return "em_fila"


def business_status_label(status: str, has_error: bool) -> str:
    return STATUS_GROUP_LABELS[business_status_group(status, has_error)]


def document_ids_matching_status_group(document_ids, groups) -> set:
    """IDs (dentre `document_ids`) cujo status de negócio está em `groups`.
    Mesma agregação Python de has_error já usada nos outros filtros — ok na
    escala de uma POC, não pensado pra milhões de documentos."""
    invalid = set(groups) - STATUS_GROUP_KEYS
    if invalid:
        raise ValueError(f"unknown status_group(s): {sorted(invalid)}")
    wanted = set(groups)
    error_ids = document_ids_with_error(document_ids)
    status_by_id = dict(
        Document.objects.filter(id__in=document_ids).values_list("id", "status")
    )
    return {
        document_id
        for document_id in document_ids
        if business_status_group(
            status_by_id.get(document_id, ""), document_id in error_ids
        )
        in wanted
    }


def unresolved_error_executions():
    """TaskExecutions ERROR que ainda são a última tentativa da sua etapa.

    Uma falha seguida de outra execução da mesma etapa (`task_name`) no mesmo
    documento já foi superada pela nova tentativa (AR-97): sem esse corte, um
    retry que deu certo deixava o documento "Erro" para sempre. É a mesma
    regra do `build_pipeline_detail`, que olha só a execução mais recente de
    cada etapa."""
    newer_same_step = TaskExecution.objects.filter(
        orchestration_run__document_id=OuterRef("orchestration_run__document_id"),
        task_name=OuterRef("task_name"),
        created_at__gt=OuterRef("created_at"),
    )
    return TaskExecution.objects.filter(status=TaskExecution.Status.ERROR).exclude(
        Exists(newer_same_step)
    )


def document_ids_with_error(document_ids) -> set:
    """IDs (dentre `document_ids`) cuja última execução de alguma etapa é
    ERROR (ver `unresolved_error_executions`)."""
    return set(
        unresolved_error_executions()
        .filter(orchestration_run__document_id__in=document_ids)
        .values_list("orchestration_run__document_id", flat=True)
    )


def latest_activity_by_document(document_ids) -> dict:
    """Última TaskExecution (por -created_at) de cada documento — a
    "transição de fase" mais recente detectada pelo pipeline. Base de
    `current_stage_by_document` e `last_status_change_by_document`: uma
    query só, reaproveitada pelas duas leituras (stage e timestamp) pra não
    duplicar o `SELECT` em quem precisa das duas."""
    tasks = (
        TaskExecution.objects.filter(orchestration_run__document_id__in=document_ids)
        .select_related("orchestration_run")
        .order_by("-created_at")
    )
    activity_by_document: dict = {}
    for task in tasks:
        activity_by_document.setdefault(
            task.orchestration_run.document_id, (task.task_name, task.created_at)
        )
    return activity_by_document


def current_stage_by_document(document_ids) -> dict:
    """Nome da etapa (`STAGE_KEYS`) em que cada documento está agora, ou
    "register" se nenhuma TaskExecution existir ainda pra ele (não começou
    o pipeline)."""
    activity_by_document = latest_activity_by_document(document_ids)
    return {
        document_id: activity_by_document.get(document_id, ("register", None))[0]
        for document_id in document_ids
    }


def last_status_change_by_document(documents) -> dict:
    """Quando cada documento entrou na fase em que está agora — o
    `created_at` da TaskExecution mais recente (ela É a transição: cada
    task registrada representa o pipeline avançando o documento pra uma
    nova etapa/status), ou `received_at` pra quem ainda não tem nenhuma
    (ainda "em fila", sem transição registrada). `documents` é um iterável
    de instâncias `Document` (precisa de `.id`/`.received_at` carregados —
    não faz outra query pra buscá-los)."""
    document_ids = [document.id for document in documents]
    activity_by_document = latest_activity_by_document(document_ids)
    result: dict = {}
    for document in documents:
        _stage, changed_at = activity_by_document.get(document.id, (None, None))
        result[document.id] = changed_at or document.received_at
    return result


def document_ids_matching_filter(document_ids, filter_value: str) -> set:
    if filter_value == "fail":
        return document_ids_with_error(document_ids)
    if filter_value == "pending":
        statuses = PENDING_DOCUMENT_STATUSES
    elif filter_value == "completed":
        statuses = COMPLETED_DOCUMENT_STATUSES
    else:
        raise ValueError(f"unknown filter '{filter_value}'")
    return set(
        Document.objects.filter(id__in=document_ids, status__in=statuses).values_list(
            "id", flat=True
        )
    )


def document_ids_matching_stage(document_ids, stage: str) -> set:
    if stage not in STAGE_KEYS:
        raise ValueError(f"unknown stage '{stage}'")
    stage_by_document = current_stage_by_document(document_ids)
    return {
        document_id
        for document_id, current_stage in stage_by_document.items()
        if current_stage == stage
    }


_PAYLOAD_KEYS_HIDDEN_FROM_DASHBOARD = {
    "document_id",  # já é o documento cujo pipeline está sendo olhado
    "validation_decision_id",  # id interno do registro, sem valor pro usuário
}


def _execution_dict(task: TaskExecution) -> dict[str, Any]:
    payload = {
        k: v
        for k, v in task.payload.items()
        if k not in _PAYLOAD_KEYS_HIDDEN_FROM_DASHBOARD
    }
    return {
        "task_id": str(task.task_id),
        "attempt": task.attempt,
        "status": task.status,
        "duration_ms": task.duration_ms,
        "error_type": task.error_type or None,
        "error_message": task.error_message or None,
        "created_at": task.created_at.isoformat(),
        # run vazio ("") = disparo automático (pipeline pós-upload); preenchido
        # = ação humana (validação, ou retry manual pelo dashboard) — ver
        # OrchestrationRun.triggered_by.
        "run_name": task.orchestration_run.name,
        "triggered_by": task.orchestration_run.triggered_by or None,
        # Saída de uma tentativa bem-sucedida (ex.: schema/confiança/campos
        # extraídos, ou decisão+motivo da validação) — já vem redigido por
        # redact_payload() (persistence.py) antes de chegar no banco.
        "payload": payload,
    }


def _active_jobs_by_step(document: Document) -> dict[str, dict[str, Any]]:
    """Job queued/running de OCR e de extração do documento (AR-91).

    Uma TaskExecution só é gravada no fim da tentativa: sem isso, um retry na
    fila aparece com o erro da tentativa anterior como se fosse o atual.
    """
    from django.db import connection
    from jobqueue.models import ProcessingJob

    jobs = ProcessingJob.objects.filter(
        tenant_schema=getattr(connection, "schema_name", ""),
        document_id=document.id,
        step__in=sorted(RETRYABLE_STEPS),
        status__in=ProcessingJob.ACTIVE_STATUSES,
    ).order_by("id")
    active: dict[str, dict[str, Any]] = {}
    for job in jobs:
        active.setdefault(
            job.step,
            {
                "id": job.id,
                "status": job.status,
                "attempts": job.attempts,
                "max_attempts": job.max_attempts,
                "created_at": job.created_at.isoformat(),
                "triggered_by": job.triggered_by or None,
            },
        )
    return active


def _latest_status(task: TaskExecution) -> str:
    """Status da etapa pela execução mais recente. Uma extração `ok` que não
    extraiu nada (AR-90: `payload.outcome = skipped_*`) vira SKIPPED."""
    if task.status == "OK" and str(
        (task.payload or {}).get("outcome") or ""
    ).startswith("skipped"):
        return "SKIPPED"
    return task.status


# Depois da aprovação a caixa "classification" mostra a conferência do ERP.
_CHECKED_STATUSES = frozenset(
    {
        Document.Status.APPROVED,
        Document.Status.ERP_INTEGRATION_REQUESTED,
        Document.Status.ERP_SENT,
        Document.Status.ERP_FAILED,
    }
)
# AWAITING_PAYMENT: dados conferidos, a despesa espera o match confirmado em Pagamentos.
_STATUS_BY_CHECK = {
    COMPLIANT: "OK",
    NON_COMPLIANT: "ERROR",
    NOT_APPLICABLE: "SKIPPED",
    AWAITING_PAYMENT: "PENDING",
}


def build_pipeline_detail(document: Document) -> dict[str, Any]:
    """Agrupa o histórico de TaskExecution do documento nos "steps" fixos do
    diagrama do dashboard, mais uma caixa estática "register" (o registro do
    documento é síncrono na request — nunca passa por @task, então não tem
    TaskExecution própria). `document_processing` e `document_validation` são
    duas OrchestrationRuns separadas (trade-off documentado em
    docs/orchestrator-poc-vs-camunda.md); esta função já lê pelas duas, já
    que agrupa por document_id, não por run_id."""
    tasks = list(
        TaskExecution.objects.filter(orchestration_run__document_id=document.id)
        .select_related("orchestration_run")
        .order_by("task_name", "-created_at")
    )
    executions_by_step: dict[str, list[TaskExecution]] = {key: [] for key in STEP_ORDER}
    for task in tasks:
        if task.task_name in executions_by_step:
            executions_by_step[task.task_name].append(task)

    steps: list[dict[str, Any]] = [
        {
            "key": "register",
            "label": "Registro",
            "status": "OK",
            "retryable": False,
            "executions": [],
        }
    ]
    implied_done = _STEPS_DONE_BY_STATUS.get(document.status, set())
    active_jobs = _active_jobs_by_step(document)
    for key in STEP_ORDER:
        step_tasks = executions_by_step[key]
        # order_by("task_name", "-created_at") deixa o mais recente primeiro
        # dentro de cada grupo de task_name. Sem execução registrada, cai no
        # que o `status` do documento já implica (ver _STEPS_DONE_BY_STATUS).
        if step_tasks:
            step_status = _latest_status(step_tasks[0])
        elif key in implied_done:
            step_status = "OK"
        else:
            step_status = "PENDING"
        # A task "validation_decision" TEM sucesso ao registrar uma rejeição
        # (fez exatamente o que devia) — mas a caixa do diagrama representa o
        # resultado de negócio, não se o mecanismo funcionou. "REJECTED" é um
        # status de step à parte (não reaproveita "ERROR": o rótulo/cor de
        # erro no frontend diz "Falhou", que seria enganoso aqui). Não mexe
        # em `executions[].status` (isso continua refletindo a execução real
        # da task, sempre OK).
        if key == "validation_decision" and document.status == Document.Status.REJECTED:
            step_status = "REJECTED"
        steps.append(
            {
                "key": key,
                "label": STEP_LABELS[key],
                "status": step_status,
                "retryable": key in RETRYABLE_STEPS,
                "executions": [_execution_dict(t) for t in step_tasks],
                "active_job": active_jobs.get(key),
            }
        )

    # "classification" é a última caixa do diagrama e, como "register", é
    # estática (sem TaskExecution própria). Depois da aprovação ela mostra a
    # conferência local contra o que a despesa do Superlógica exige
    # (erp_check, só leitura): "OK" se passa, "ERROR" se falta algo, "SKIPPED"
    # se o documento não gera despesa própria, "PENDING" (com o check) se só falta
    # o match de pagamento confirmado. ERP_FAILED continua erro. "OK"
    # não garante que o ERP aceite: fornecedor e duplicidade só ele confere.
    classification_status = "PENDING"
    check = None
    if document.status in _CHECKED_STATUSES:
        check = check_document(document)
        classification_status = _STATUS_BY_CHECK[check["status"]]
    if document.status == Document.Status.ERP_FAILED:
        classification_status = "ERROR"
    steps.append(
        {
            "key": "classification",
            "label": "Classificação",
            "status": classification_status,
            "retryable": False,
            "executions": [],
            "check": check,
        }
    )

    return {
        "document_id": str(document.id),
        "original_filename": document.original_filename,
        "steps": steps,
    }


# Rótulos amigáveis das etapas do pipeline pra tela de estatísticas (a mesma
# noção de "onde o processo está" da coluna Status, com um pouco mais de
# granularidade). "register" = ainda não começou a ser processado.
STAGE_LABELS = {
    "register": "Em fila",
    "ocr": "Ingestão (OCR)",
    "extraction": "Ingestão (extração)",
    "validation_decision": "Validação",
    "classification": "Classificação",
}
STAGE_KEYS_WITH_CLASSIFICATION = [*STAGE_KEYS, "classification"]


def build_process_stats() -> dict[str, Any]:
    """Agrega números sobre todos os processos pra tela de estatísticas —
    quantos em cada fase, quantos com erro, volume, tempos médios. Agregação
    em Python/ORM sobre toda a base: ok pra POC, não pensado pra milhões de
    documentos (mesma ressalva do dashboard de processos)."""
    documents = list(Document.objects.values_list("id", "status"))
    all_ids = [row[0] for row in documents]
    total = len(documents)

    error_doc_ids = {
        doc_id
        for doc_id in unresolved_error_executions().values_list(
            "orchestration_run__document_id", flat=True
        )
        if doc_id is not None
    }

    # --- por status "de negócio" (os 4 rótulos da coluna Status) ---
    by_status = {key: 0 for key in STATUS_GROUP_LABELS}
    for doc_id, status_value in documents:
        by_status[business_status_group(status_value, doc_id in error_doc_ids)] += 1

    # --- por etapa atual do pipeline (mais granular que o status) ---
    # "classification" e "validation_decision" não dependem de existir uma
    # TaskExecution: o `status` já diz que o documento está esperando lá
    # (achado real, via docker: um documento em VALIDATION_PENDING cuja
    # extração rodou mas ninguém decidiu ainda não tem TaskExecution de
    # validation_decision — cair pra "register"/"em fila" via
    # current_stage_by_document estaria errado). Só ocr/extraction seguem o
    # histórico de execução, que é o que faz sentido pra elas (ainda em
    # ingestão de verdade).
    stage_by_document = current_stage_by_document(all_ids)
    by_stage = {key: 0 for key in STAGE_KEYS_WITH_CLASSIFICATION}
    for doc_id, status_value in documents:
        if status_value in _CLASSIFICATION_STATUSES:
            stage = "classification"
        elif status_value == Document.Status.VALIDATION_PENDING:
            stage = "validation_decision"
        else:
            stage = stage_by_document.get(doc_id, "register")
        by_stage[stage] = by_stage.get(stage, 0) + 1

    # --- erros ---
    error_executions = TaskExecution.objects.filter(status=TaskExecution.Status.ERROR)
    errors_by_step = {
        STAGE_LABELS.get(row["task_name"], row["task_name"]): row["n"]
        for row in error_executions.values("task_name").annotate(n=Count("id"))
    }
    errors_by_type = {
        (row["error_type"] or "Desconhecido"): row["n"]
        for row in error_executions.values("error_type").annotate(n=Count("id"))
    }

    # --- resultado da validação humana ---
    approved = Document.objects.filter(
        status__in=[
            Document.Status.APPROVED,
            Document.Status.ERP_INTEGRATION_REQUESTED,
            Document.Status.ERP_SENT,
            Document.Status.ERP_FAILED,
        ]
    ).count()
    rejected = Document.objects.filter(status=Document.Status.REJECTED).count()

    # --- volume por janela de tempo ---
    now = timezone.now()
    volume = {
        "last_24h": Document.objects.filter(
            received_at__gte=now - timedelta(hours=24)
        ).count(),
        "last_7d": Document.objects.filter(
            received_at__gte=now - timedelta(days=7)
        ).count(),
        "last_30d": Document.objects.filter(
            received_at__gte=now - timedelta(days=30)
        ).count(),
    }

    # --- tempo médio por etapa (ms), só tentativas bem-sucedidas ---
    avg_duration_ms = {
        STAGE_LABELS.get(row["task_name"], row["task_name"]): round(row["avg"] or 0)
        for row in TaskExecution.objects.filter(status=TaskExecution.Status.OK)
        .values("task_name")
        .annotate(avg=Avg("duration_ms"))
        if row["avg"]
    }

    # --- retries manuais (execuções disparadas por uma pessoa, fora a
    # decisão de validação em si) ---
    manual_retries = (
        TaskExecution.objects.exclude(orchestration_run__triggered_by="")
        .exclude(orchestration_run__name="document_validation")
        .count()
    )

    return {
        "total": total,
        "by_status": by_status,
        "by_stage": by_stage,
        "errors": {
            "documents_with_error": len(error_doc_ids & set(all_ids)),
            "by_step": errors_by_step,
            "by_type": errors_by_type,
        },
        "validation": {"approved": approved, "rejected": rejected},
        "volume": volume,
        "avg_duration_ms": avg_duration_ms,
        "manual_retries": manual_retries,
    }


class RetryAlreadyRunningError(Exception):
    """Já existe um job ativo de OCR ou extração para o documento.

    `job_id` é o job ativo que barrou o retry (vai no 409)."""

    def __init__(self, message: str, *, job_id: int | None = None) -> None:
        super().__init__(message)
        self.job_id = job_id


def _already_running_message(step: str) -> str:
    return (
        f"Já existe uma execução de '{STEP_LABELS.get(step, step)}' em andamento "
        "para este documento — aguarde ela terminar."
    )


def enqueue_retry_step(document_id, step: str, *, triggered_by: str):
    """Enfileira o retry da etapa (AR-31) e devolve o `ProcessingJob`.

    O worker abre o run `retry_<step>` (via `payload["run_name"]`), e o retry de
    `ocr` encadeia a extração no mesmo run. O retry vai com `payload["force"]`
    (AR-33): quem pede para repetir quer rodar de novo, mesmo com o resultado já
    gravado, e o `force` do OCR passa à extração encadeada. Recusa com 409 se o documento já tem
    um job ativo de OCR ou de extração. A constraint parcial do
    `ProcessingJob` cobre a corrida entre dois retries da mesma etapa.
    """
    from django.db import transaction
    from jobqueue.services import FORCE_KEY, RUN_NAME_KEY, active_job, enqueue

    if step not in RETRYABLE_STEPS:
        raise ValueError(f"step '{step}' is not retryable")

    with transaction.atomic():
        existing = active_job(document_id, sorted(RETRYABLE_STEPS))
        if existing is not None:
            raise RetryAlreadyRunningError(
                _already_running_message(existing.step), job_id=existing.id
            )
        job, created = enqueue(
            document_id,
            step,
            triggered_by=triggered_by,
            payload={RUN_NAME_KEY: f"retry_{step}", FORCE_KEY: True},
        )
        if not created:
            raise RetryAlreadyRunningError(
                _already_running_message(job.step), job_id=job.id
            )
    return job
