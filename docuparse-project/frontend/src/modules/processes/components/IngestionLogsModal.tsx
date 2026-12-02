import { Loader2, X } from 'lucide-react'
import { useBodyScrollLock } from '../../../shared/hooks'
import type { ProcessPipeline, ProcessStep } from '../types'
import { IngestionLogEntry, type LogRow } from './IngestionLogEntry'
import { RetryExtractionButton } from './RetryExtractionButton'

const INGESTION_STEPS = new Set(['ocr', 'extraction'])

/** Execuções da ingestão, mais recentes primeiro. O número da tentativa é a
 * ordem da execução na etapa: o `attempt` do job recomeça em 1 a cada retry
 * manual, que cria um job novo (AR-97). Uma execução seguida de outra da mesma
 * etapa, ou de um job ativo (AR-91), é tentativa anterior. */
function collectLogs(pipeline: ProcessPipeline): LogRow[] {
    const rows: LogRow[] = []
    for (const step of pipeline.steps) {
        if (!INGESTION_STEPS.has(step.key)) continue
        const chronological = [...step.executions].sort((a, b) => a.created_at.localeCompare(b.created_at))
        chronological.forEach((execution, index) => {
            rows.push({
                ...execution,
                stepLabel: step.label,
                sequence: index + 1,
                superseded: index < chronological.length - 1 || Boolean(step.active_job),
            })
        })
    }
    return rows.sort((a, b) => b.created_at.localeCompare(a.created_at))
}

/** Etapa da ingestão com job na fila ou rodando (AR-91), se houver. */
function activeIngestionStep(pipeline: ProcessPipeline): ProcessStep | undefined {
    return pipeline.steps.find((step) => INGESTION_STEPS.has(step.key) && step.active_job)
}

/** A extração terminou em erro ou sem extrair (AR-90) e o backend aceita
 * repeti-la (AR-39). Com uma tentativa já na fila, o botão some (AR-91). */
function extractionCanRetry(pipeline: ProcessPipeline): boolean {
    if (activeIngestionStep(pipeline)) return false
    const extraction = pipeline.steps.find((step) => step.key === 'extraction')
    return Boolean(
        extraction && (extraction.status === 'ERROR' || extraction.status === 'SKIPPED') && extraction.retryable,
    )
}

function ActiveJobBanner({ step }: { step: ProcessStep }) {
    const running = step.active_job?.status === 'running'
    return (
        <div
            role="status"
            className="mb-3 flex flex-shrink-0 items-start gap-2 rounded-md border border-sky-200 bg-sky-50 p-3 text-sm text-sky-900"
        >
            <Loader2 size={16} aria-hidden="true" className="mt-0.5 shrink-0 animate-spin" />
            <span>
                Nova tentativa de {step.label.toLowerCase()} {running ? 'em execução' : 'na fila'}. Os erros abaixo são
                de tentativas anteriores; esta janela se atualiza sozinha.
            </span>
        </div>
    )
}

/** Popup só-leitura com o histórico técnico da Ingestão — aberto ao clicar na
 * caixa "Ingestão" quando ela está em erro ou sem extração. */
export function IngestionLogsModal({ pipeline, onClose }: { pipeline: ProcessPipeline; onClose: () => void }) {
    useBodyScrollLock()
    const logs = collectLogs(pipeline)
    const activeStep = activeIngestionStep(pipeline)

    return (
        <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
            onClick={(event) => {
                if (event.target === event.currentTarget) onClose()
            }}
            onKeyDown={(event) => {
                if (event.key === 'Escape') onClose()
            }}
            role="button"
            tabIndex={0}
            aria-label="Fechar logs"
        >
            <div
                className="flex max-h-[80vh] w-full max-w-2xl flex-col rounded-xl bg-white p-6 shadow-lg"
                role="dialog"
                aria-modal="true"
                aria-label="Logs da ingestão"
            >
                <div className="mb-4 flex flex-shrink-0 items-start justify-between gap-4">
                    <div className="min-w-0">
                        <h3 className="text-base font-semibold text-zinc-900">Logs da ingestão</h3>
                        <p className="mt-0.5 truncate text-sm text-zinc-700" title={pipeline.original_filename}>
                            {pipeline.original_filename || 'Documento sem nome'}
                        </p>
                        <p className="mt-0.5 font-mono text-xs text-zinc-500">ID {pipeline.document_id}</p>
                    </div>
                    <button
                        type="button"
                        onClick={onClose}
                        aria-label="Fechar"
                        className="text-zinc-400 hover:text-zinc-700"
                    >
                        <X size={20} aria-hidden="true" />
                    </button>
                </div>

                {activeStep ? <ActiveJobBanner step={activeStep} /> : null}

                {logs.length === 0 ? (
                    <p className="text-sm text-zinc-500">Nenhum registro de execução disponível.</p>
                ) : (
                    <ul className="flex-1 space-y-2 overflow-auto">
                        {logs.map((log) => (
                            <IngestionLogEntry key={log.task_id} log={log} />
                        ))}
                    </ul>
                )}

                {extractionCanRetry(pipeline) ? <RetryExtractionButton documentId={pipeline.document_id} /> : null}
            </div>
        </div>
    )
}
