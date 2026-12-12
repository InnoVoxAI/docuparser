import { useId } from 'react'
import { useAuth } from '../../auth'
import { useApprovalSettings } from '../hooks/useApprovalSettings'
import type { AutoApprovalKind } from '../schemas/approvalSettingsSchema'

const DESCRIPTIONS: Record<AutoApprovalKind, (threshold: string) => string> = {
    documents: (threshold) =>
        `Documentos novos com confiança de extração de pelo menos ${threshold} são aprovados sem passar por esta tela. Os demais continuam esperando a sua revisão.`,
    payments: (threshold) =>
        `Agrupamentos sugeridos pelo sistema são confirmados quando a nota e todos os boletos já estão aprovados, cada um com confiança de pelo menos ${threshold}. Agrupamentos montados à mão continuam esperando a sua confirmação.`,
}

/**
 * Checkbox "Aprovação automática" do tenant, nas telas de Validação e de Pagamentos.
 * Só quem pode validar documentos muda a opção; os demais a veem desabilitada.
 */
export function AutoApprovalToggle({ kind }: { kind: AutoApprovalKind }) {
    const { hasPermission } = useAuth()
    const settings = useApprovalSettings(kind)
    const descriptionId = useId()
    const canEdit = hasPermission('documents.validate')
    const threshold = `${Math.round(settings.minConfidence * 100)}%`
    const error = settings.loadError || settings.saveError

    return (
        <div className="mb-4 rounded-md border border-zinc-200 bg-white px-3 py-2">
            <label className="flex items-center gap-2 text-sm font-medium text-zinc-900">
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
            <p id={descriptionId} className="mt-1 text-xs text-zinc-500">
                {DESCRIPTIONS[kind](threshold)}
            </p>
            {error ? (
                <p role="alert" className="mt-1 text-xs text-red-700">
                    {error}
                </p>
            ) : null}
        </div>
    )
}
