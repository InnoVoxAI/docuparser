import { useQuery } from '@tanstack/react-query'
import type { Query } from '@tanstack/react-query'
import { api } from '../../../shared/lib/http'
import { readError } from '../../../shared/utils'
import type { ProcessPipeline } from '../types'
import { processKeys } from './queryKeys'

async function fetchPipeline(documentId: string): Promise<ProcessPipeline> {
    const response = await api.get<ProcessPipeline>(`/documents/${documentId}/pipeline`)
    return response.data
}

/**
 * Detalhe do diagrama pro documento selecionado. Poll curto enquanto algum
 * step ainda estiver PENDING — limitação honesta: como uma TaskExecution só
 * é gravada ao FINAL da tentativa, o "rodando agora" vem do `active_job` da
 * etapa (AR-91), que também mantém o poll ligado.
 */
export function useProcessPipelineQuery(documentId: string | null) {
    const query = useQuery({
        queryKey: processKeys.pipeline(documentId ?? ''),
        queryFn: () => fetchPipeline(documentId as string),
        enabled: Boolean(documentId),
        refetchInterval: (currentQuery: Query<ProcessPipeline>) => {
            const currentData = currentQuery.state.data
            if (!currentData) return false
            // Só re-busca enquanto a *ingestão* (ocr/extração) ainda está em
            // andamento. "Validação" e "Classificação" ficam PENDING esperando
            // ação humana / etapa externa — não vale ficar batendo no servidor.
            // Um job ativo (retry na fila ou rodando, AR-91) também conta.
            const ingesting = currentData.steps.some(
                (step) =>
                    (step.key === 'ocr' || step.key === 'extraction') &&
                    (step.status === 'PENDING' || Boolean(step.active_job)),
            )
            return ingesting ? 3000 : false
        },
    })

    return {
        data: query.data,
        loading: query.isLoading,
        error: query.error ? readError(query.error, 'Nao foi possivel carregar o processo.') : '',
        refresh: async () => {
            await query.refetch()
        },
    }
}
