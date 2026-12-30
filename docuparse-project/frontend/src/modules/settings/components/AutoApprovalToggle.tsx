import { useId } from 'react'
import { useAuth } from '../../auth'
import { useApprovalSettings } from '../hooks/useApprovalSettings'
import type { AutoApprovalKind } from '../schemas/approvalSettingsSchema'

const DESCRIPTIONS: Record<AutoApprovalKind, (threshold: string) => string> = {
    documents: (threshold) =>
        `Documentos novos com confiança de extração de pelo menos ${threshold} são aprovados sem passar pela validação. Os demais continuam esperando a sua revisão.`,
    payments: (threshold) =>
        `Agrupamentos sugeridos pelo sistema são confirmados quando a nota e todos os boletos já estão aprovados, cada um com confiança de pelo menos ${threshold}. Agrupamentos montados à mão continuam esperando a sua confirmação.`,
}

type AutoApprovalToggleProps = {
    kind: AutoApprovalKind
    /** `card` (padrão): caixa com a explicação visível, no topo de Pagamentos.
     * `inline`: só o checkbox, para a barra de ferramentas da Visão Geral; a
     * explicação vira dica ao passar o mouse e continua ligada ao checkbox
     * para leitores de tela. */
    variant?: 'card' | 'inline'
}

/**
 * Checkbox "Aprovação automática" do tenant: o de documentos fica na barra da
 * Visão Geral de Processos, o de pagamentos na tela de Pagamentos.
 * Só quem pode validar documentos muda a opção; os demais a veem desabilitada.
 */
export function AutoApprovalToggle({ kind, variant = 'card' }: AutoApprovalToggleProps) {
    const { hasPermission } = useAuth()
    const settings = useApprovalSettings(kind)
    const descriptionId = useId()
    const canEdit = hasPermission('documents.validate')
    const threshold = `${Math.round(settings.minConfidence * 100)}%`
    const description = DESCRIPTIONS[kind](threshold)
    const error = settings.loadError || settings.saveError
    const inline = variant === 'inline'

    return (
        <div className={inline ? 'flex flex-col' : 'mb-4 rounded-md border border-zinc-200 bg-white px-3 py-2'}>
            <label
                title={inline ? description : undefined}
                className={`flex items-center gap-2 text-sm font-medium text-zinc-900${inline ? ' h-9 whitespace-nowrap' : ''}`}
            >
                <input
                    type="checkbox"
                    checked={settings.enabled}
                    disabled={!canEdit || settings.isLoading || settings.saving || Boolean(settings.loadError)}
                    onChange={(event) => settings.setEnabled(event.target.checked)}
                    aria-describedby={descriptionId}
                    className="h-4 w-4 rounded border-zinc-300"
                />
                Aprovação automática
            </label>
            <p id={descriptionId} className={inline ? 'sr-only' : 'mt-1 text-xs text-zinc-500'}>
                {description}
            </p>
            {error ? (
                <p role="alert" className="mt-1 text-xs text-red-700">
                    {error}
                </p>
            ) : null}
        </div>
    )
}
