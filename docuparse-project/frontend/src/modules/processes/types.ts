import type { Paginated } from '../../types'
import type { ErpState } from '../../shared/utils'

export type { Paginated }

// "classification" é a última caixa do diagrama: depois da validação humana, mostra
// a conferência local do documento contra o que o Superlógica exige.
export type StepKey = 'register' | 'ocr' | 'extraction' | 'validation_decision' | 'classification'

/**
 * Status "de negócio" — os 4 rótulos que a coluna Status da Visão Geral de
 * Processos mostra, no lugar dos ~11 valores técnicos de `Document.status`.
 * Espelha `STATUS_GROUP_LABELS` do backend (`services/process_dashboard.py`).
 */
export type ProcessStatusGroup = 'em_fila' | 'aguardando_validacao' | 'aguardando_classificacao' | 'erro'

export const STATUS_GROUP_LABELS: Record<ProcessStatusGroup, string> = {
    em_fila: 'Em Fila',
    aguardando_validacao: 'Aguardando validação',
    aguardando_classificacao: 'Aguardando classificação',
    erro: 'Erro',
}

/** Ordem dos chips de filtro no topo da tabela. */
export const STATUS_GROUP_ORDER: ProcessStatusGroup[] = [
    'em_fila',
    'aguardando_validacao',
    'aguardando_classificacao',
    'erro',
]

/** Linha da tabela da Visão Geral — o detalhe (breakdown) vem de ProcessPipeline. */
export interface ProcessSummary {
    id: string
    original_filename: string
    channel: string
    status: string
    /** Rótulo "de negócio" pré-calculado pelo backend (ver ProcessStatusGroup). */
    status_label: string
    received_at: string
    has_error: boolean
    current_stage: StepKey
    /** Quando o processo entrou na fase atual (última transição de status
     * detectada pelo backend) — `received_at` enquanto ainda "em fila". */
    last_status_change_at: string | null
    /** Estado do lançamento da despesa no ERP ('none' quando não há nada a lançar). */
    erp_state?: ErpState
}

/** Colunas pelas quais a tabela pode ser ordenada — espelha `ORDERING_FIELDS`
 * do backend (`services/process_dashboard.py`). */
export type ProcessOrderingField = 'original_filename' | 'status_label' | 'last_status_change_at'

/** Sentido da ordenação de uma coluna: nenhum (default do backend, mais
 * recente primeiro), ascendente ou descendente. */
export type SortDirection = 'asc' | 'desc'

export interface ProcessListParams {
    page: number
    page_size: number
    search?: string
    /** CSV de ProcessStatusGroup (chips são multi-seleção). */
    status_group?: string
    /** `<campo>` (asc) ou `-<campo>` (desc) — ver ProcessOrderingField. */
    ordering?: string
}

/** Resposta de `GET /processes/stats` — números agregados de todos os processos. */
export interface ProcessStats {
    total: number
    by_status: Record<ProcessStatusGroup, number>
    /** Chave = etapa do pipeline; valor pré-rotulado pelo backend em `by_stage` usa a chave técnica. */
    by_stage: Record<string, number>
    errors: {
        documents_with_error: number
        /** Chave já é o rótulo amigável da etapa. */
        by_step: Record<string, number>
        by_type: Record<string, number>
    }
    validation: { approved: number; rejected: number }
    volume: { last_24h: number; last_7d: number; last_30d: number }
    /** Chave já é o rótulo amigável da etapa; valor em milissegundos. */
    avg_duration_ms: Record<string, number>
    manual_retries: number
}

/** Rótulos das etapas do pipeline (espelha `STAGE_LABELS` do backend). */
export const STAGE_LABELS: Record<string, string> = {
    register: 'Em fila',
    ocr: 'Ingestão (OCR)',
    extraction: 'Ingestão (extração)',
    validation_decision: 'Validação',
    classification: 'Classificação',
}

export type StepExecutionStatus = 'OK' | 'ERROR'
// 'REJECTED' só existe no nível do step (validation_decision quando o
// documento foi rejeitado) — a execução em si sempre foi bem-sucedida
// (StepExecutionStatus), o rejeitado é o resultado de negócio, não a task.
// 'SKIPPED' (AR-90): a extração terminou sem chamar o LLM (ex.: sem schema
// para o layout). A execução é OK; o motivo vem em `payload.outcome`.
export type StepStatus = StepExecutionStatus | 'PENDING' | 'REJECTED' | 'SKIPPED'

export interface StepExecution {
    task_id: string
    attempt: number
    status: StepExecutionStatus
    duration_ms: number
    error_type: string | null
    error_message: string | null
    created_at: string
    /** Nome da orchestration_run dona desta execução (ex.: "document_processing",
     * "retry_ocr", "document_validation") — não exibido diretamente, só usado
     * como contexto; `triggered_by` já resume o que importa pro usuário. */
    run_name: string
    /** null = disparo automático (pipeline pós-upload); caso contrário, o
     * username de quem clicou "Tentar novamente" ou tomou a decisão. */
    triggered_by: string | null
    /** Saída da tentativa (schema/confiança/campos extraídos, decisão+motivo
     * da validação, etc.) — shape varia por step, já vem redigida do backend. */
    payload: Record<string, unknown>
}

/** Job da fila ainda não concluído (AR-91). A TaskExecution só existe no fim
 * da tentativa: enquanto o job está aqui, a última execução é a anterior. */
export interface ActiveJob {
    id: number
    status: 'queued' | 'running'
    attempts: number
    max_attempts: number
    created_at: string
    triggered_by: string | null
}

export interface ProcessStep {
    key: StepKey
    label: string
    status: StepStatus
    retryable: boolean
    executions: StepExecution[]
    /** Só em `ocr` e `extraction`; null sem job ativo. */
    active_job?: ActiveJob | null
    /** Só em `classification`, depois da aprovação: a conferência local contra o
     * Superlógica (o detalhe completo vem de GET /documents/:id/erp/check). */
    check?: StepErpCheck | null
}

/** Resumo da conferência que a caixa "Classificação" precisa. */
export interface StepErpCheck {
    /** awaiting_payment: dados conferidos, a despesa espera o match em Pagamentos. */
    status: 'compliant' | 'non_compliant' | 'not_applicable' | 'awaiting_payment'
    errors: { code: string }[]
}

/** O agrupamento de pagamento do documento (nota fiscal e boletos), só com o que a
 * caixa "Match de pagamento" lê. Vem de `/payment-processes?document_id=`. */
export interface PaymentMatch {
    status: 'PENDING' | 'CONFIRMED' | 'REJECTED'
    invoice: { id: string; original_filename: string }
    boletos: { id: string }[]
}

export interface ProcessPipeline {
    document_id: string
    original_filename: string
    steps: ProcessStep[]
}
