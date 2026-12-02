import { describeStepError } from '../../../shared/utils'
import type { StepExecution } from '../types'

export interface LogRow extends StepExecution {
    stepLabel: string
    /** Ordem da execução na etapa (1 = a primeira), não o `attempt` do job. */
    sequence: number
    /** Já há uma execução mais nova da mesma etapa, ou um job na fila/rodando. */
    superseded: boolean
}

function formatDateTime(value: string): string {
    return new Date(value).toLocaleString('pt-BR')
}

/** Motivo de uma extração `ok` que não extraiu nada (AR-90, `payload.outcome`). */
export function describeSkippedOutcome(payload: Record<string, unknown>): string | null {
    const outcome = typeof payload.outcome === 'string' ? payload.outcome : ''
    if (!outcome.startsWith('skipped')) return null
    if (outcome === 'skipped_no_schema') {
        const hints = [
            payload.layout ? `layout ${String(payload.layout)}` : '',
            payload.document_type ? `tipo ${String(payload.document_type)}` : '',
        ]
            .filter(Boolean)
            .join(', ')
        return (
            `Nenhum schema de extração configurado para este documento${hints ? ` (${hints})` : ''}. ` +
            'Cadastre um schema e tente a extração de novo.'
        )
    }
    if (outcome === 'skipped_no_text') return 'O OCR não encontrou texto no documento, então não houve extração.'
    if (outcome === 'skipped_unreadable_text')
        return 'Não foi possível ler o texto gravado pelo OCR, então não houve extração.'
    if (outcome === 'skipped_disabled') return 'A extração automática está desligada neste ambiente.'
    return 'A extração terminou sem extrair nenhum campo.'
}

type Tone = 'ok' | 'error' | 'skipped' | 'previous'

const TONE_STYLES: Record<Tone, string> = {
    ok: 'border-emerald-200 bg-emerald-50',
    error: 'border-red-200 bg-red-50',
    skipped: 'border-amber-200 bg-amber-50',
    previous: 'border-zinc-200 bg-zinc-50',
}

/** Uma tentativa no histórico da ingestão. `log.superseded` = já há uma nova
 * tentativa (AR-91/AR-97): o erro fica em cinza, como anterior. */
export function IngestionLogEntry({ log }: { log: LogRow }) {
    const { superseded } = log
    const skippedReason = log.status === 'OK' ? describeSkippedOutcome(log.payload ?? {}) : null
    let tone: Tone = 'ok'
    if (log.status === 'ERROR') tone = superseded ? 'previous' : 'error'
    else if (skippedReason) tone = 'skipped'

    let result = 'sucesso'
    if (log.status === 'ERROR') result = superseded ? 'erro, tentativa anterior' : 'erro'
    else if (skippedReason) result = 'sem extração'

    return (
        <li className={`rounded-md border p-3 text-sm ${TONE_STYLES[tone]}`}>
            <div className="flex items-center justify-between font-medium text-zinc-800">
                <span>
                    {log.stepLabel} — tentativa {log.sequence} ({result})
                </span>
                <span className="text-xs font-normal text-zinc-500">{formatDateTime(log.created_at)}</span>
            </div>
            {log.error_message ? (
                <>
                    <p className={`mt-1 text-sm ${superseded ? 'text-zinc-600' : 'text-red-800'}`}>
                        {describeStepError(log.error_type, log.error_message)}
                    </p>
                    <details className="mt-2 text-xs text-zinc-600">
                        <summary className="cursor-pointer">Detalhes técnicos</summary>
                        <pre className="mt-2 overflow-auto whitespace-pre-wrap rounded bg-zinc-950 p-3 text-xs text-zinc-50">
                            {log.error_type ? `${log.error_type}: ` : ''}
                            {log.error_message}
                        </pre>
                    </details>
                </>
            ) : skippedReason ? (
                <p className="mt-1 text-sm text-amber-900">{skippedReason}</p>
            ) : (
                <p className="mt-1 text-xs text-zinc-500">Concluída sem erros.</p>
            )}
        </li>
    )
}
