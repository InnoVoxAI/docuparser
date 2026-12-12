import { AlertTriangle, Check, ChevronRight, CircleSlash, Clock, Hourglass, Loader2 } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { deriveBoxes, type BoxModel, type BoxState } from '../processBoxes'
import type { PaymentMatch, ProcessPipeline } from '../types'

const STATE_STYLES: Record<BoxState, string> = {
    pending: 'border-zinc-200 bg-zinc-50 text-zinc-400',
    current: 'border-sky-300 bg-sky-50 text-sky-800',
    done: 'border-emerald-300 bg-emerald-50 text-emerald-800',
    error: 'border-red-300 bg-red-50 text-red-800',
    rejected: 'border-red-300 bg-red-50 text-red-800',
    skipped: 'border-amber-300 bg-amber-50 text-amber-800',
    attention: 'border-amber-300 bg-amber-50 text-amber-800',
}

const STATE_ICON: Record<BoxState, LucideIcon> = {
    pending: Clock,
    current: Loader2,
    done: Check,
    error: AlertTriangle,
    rejected: AlertTriangle,
    skipped: CircleSlash,
    attention: Hourglass,
}

const STATE_TEXT: Record<BoxState, string> = {
    pending: 'Aguardando',
    current: 'Em andamento',
    done: 'Concluído',
    error: 'Erro',
    rejected: 'Rejeitado',
    skipped: 'Sem extração',
    attention: 'Aguardando confirmação',
}

function Box({
    box,
    onOpenLogs,
    onOpenValidation,
    onOpenMatch,
}: {
    box: BoxModel
    onOpenLogs: () => void
    onOpenValidation: () => void
    onOpenMatch: () => void
}) {
    const Icon = STATE_ICON[box.state]
    const stateText = box.stateText ?? STATE_TEXT[box.state]
    const className = `flex w-full flex-col gap-1 rounded-lg border px-4 py-3 text-left ${STATE_STYLES[box.state]}`
    const body = (
        <>
            <span className="flex items-center gap-1.5 text-sm font-semibold">
                <Icon size={15} aria-hidden="true" className={box.state === 'current' ? 'animate-spin' : ''} />
                {box.label}
            </span>
            <span className="text-xs font-medium opacity-80">{stateText}</span>
        </>
    )

    if (box.action === 'logs') {
        return (
            <button type="button" onClick={onOpenLogs} className={`${className} hover:brightness-95`} title={box.hint}>
                {body}
                <span className="mt-0.5 text-xs font-normal opacity-70">
                    {box.state === 'skipped' ? 'Ver o motivo' : 'Ver logs do erro'}
                </span>
            </button>
        )
    }
    if (box.action === 'validate' || box.action === 'match') {
        return (
            <button
                type="button"
                onClick={box.action === 'match' ? onOpenMatch : onOpenValidation}
                className={`${className} hover:brightness-95`}
                title={box.hint}
            >
                {body}
                <span className="mt-0.5 text-xs font-normal opacity-70">{box.actionText}</span>
            </button>
        )
    }
    return (
        <div className={className} title={box.hint} aria-label={`${box.label}: ${stateText}`}>
            {body}
        </div>
    )
}

export function ProcessBreakdown({
    pipeline,
    match,
    onOpenLogs,
    onOpenValidation,
    onOpenMatch = () => {},
}: {
    pipeline: ProcessPipeline
    /** Match de pagamento do documento: `undefined` carregando, `null` sem match. */
    match?: PaymentMatch | null
    onOpenLogs: () => void
    onOpenValidation: () => void
    onOpenMatch?: () => void
}) {
    const boxes = deriveBoxes(pipeline, match)
    return (
        <ol className="flex flex-col gap-2 sm:flex-row sm:items-stretch" aria-label="Etapas do processo">
            {boxes.map((box, index) => (
                <li key={box.key} className="flex flex-1 items-center gap-2">
                    <div className="flex-1">
                        <Box
                            box={box}
                            onOpenLogs={onOpenLogs}
                            onOpenValidation={onOpenValidation}
                            onOpenMatch={onOpenMatch}
                        />
                    </div>
                    {index < boxes.length - 1 ? (
                        <ChevronRight size={16} aria-hidden="true" className="hidden shrink-0 text-zinc-300 sm:block" />
                    ) : null}
                </li>
            ))}
        </ol>
    )
}
