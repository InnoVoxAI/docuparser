import { RefreshCw } from 'lucide-react'
import { useAuth } from '../../auth'
import { Alert } from '../../../shared/components'
import { readError } from '../../../shared/utils'
import { useRetryStepMutation } from '../hooks/useRetryStepMutation'

/**
 * "Tentar extração de novo" (AR-39). Antes a extração que falhava de vez (ex.: read
 * timeout do langextract) deixava o documento parado na ingestão sem ação na tela.
 * Chama `POST /documents/:id/retry/extraction`, que exige `operations.access`.
 */
export function RetryExtractionButton({ documentId }: { documentId: string }) {
    const { hasPermission } = useAuth()
    const mutation = useRetryStepMutation(documentId, 'extraction')

    if (!hasPermission('operations.access')) return null

    if (mutation.isSuccess) {
        return (
            <Alert tone="success" className="mt-4">
                Nova extração enfileirada. O andamento aparece no processo em instantes.
            </Alert>
        )
    }

    return (
        <div className="mt-4 flex flex-shrink-0 flex-col gap-2">
            {mutation.isError ? (
                <Alert tone="error" className="">
                    {readError(mutation.error, 'Não foi possível pedir a nova extração. Tente de novo.')}
                </Alert>
            ) : null}
            <button
                type="button"
                onClick={() => mutation.mutate()}
                disabled={mutation.isPending}
                className="inline-flex items-center justify-center gap-2 self-end rounded border border-zinc-300 bg-white px-3 py-1.5 text-sm font-medium text-zinc-800 hover:bg-zinc-100 disabled:cursor-not-allowed disabled:opacity-60"
            >
                <RefreshCw size={14} aria-hidden="true" className={mutation.isPending ? 'animate-spin' : ''} />
                {mutation.isPending ? 'Enfileirando...' : 'Tentar extração de novo'}
            </button>
        </div>
    )
}
