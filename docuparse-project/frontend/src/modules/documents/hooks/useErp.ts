import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { readError } from '../../../shared/utils'
import { confirmErpSend, fetchErpCheck, fetchErpDetail, retryErpSend } from '../services/erp.service'
import { erpKeys } from './queryKeys'

const POLL_WHILE_SENDING_MS = 3_000

/** Estado do lançamento no ERP; consulta de novo enquanto o envio está em andamento. */
export function useErpDetail(documentId: string, options: { enabled?: boolean } = {}) {
    return useQuery({
        queryKey: erpKeys.detail(documentId),
        queryFn: () => fetchErpDetail(documentId),
        enabled: (options.enabled ?? true) && Boolean(documentId),
        refetchInterval: (query) => (query.state.data?.state === 'sending' ? POLL_WHILE_SENDING_MS : false),
    })
}

/**
 * Conferência local contra o Superlógica. `refresh` refaz a conferência e o estado do
 * lançamento depois de uma correção (campos, condomínio ou conta).
 */
export function useErpCheck(documentId: string) {
    const queryClient = useQueryClient()
    const query = useQuery({
        queryKey: erpKeys.check(documentId),
        queryFn: () => fetchErpCheck(documentId),
        enabled: Boolean(documentId),
        // Muda a cada correção salva; `refresh` invalida na hora.
        staleTime: 0,
    })
    const refresh = async () => {
        await Promise.all([
            queryClient.invalidateQueries({ queryKey: erpKeys.check(documentId) }),
            queryClient.invalidateQueries({ queryKey: erpKeys.detail(documentId) }),
        ])
    }
    return {
        check: query.data ?? null,
        loading: query.isLoading,
        error: query.isError ? readError(query.error, 'Não foi possível conferir o documento.') : '',
        refresh,
    }
}

/** Confirmar o envio e repetir uma falha retentável. */
export function useErpActions(documentId: string, onChanged?: () => void | Promise<unknown>) {
    const queryClient = useQueryClient()
    const refresh = async () => {
        await queryClient.invalidateQueries({ queryKey: erpKeys.detail(documentId) })
        await onChanged?.()
    }
    const confirm = useMutation({ mutationFn: () => confirmErpSend(documentId), onSuccess: refresh })
    const retry = useMutation({ mutationFn: () => retryErpSend(documentId), onSuccess: refresh })
    const failure = confirm.error ?? retry.error
    return {
        // O erro fica em `error`; as ações nunca rejeitam, para não escapar do clique.
        confirm: async (): Promise<boolean> => {
            try {
                await confirm.mutateAsync()
                return true
            } catch {
                return false
            }
        },
        retry: () => retry.mutate(),
        busy: confirm.isPending || retry.isPending,
        error: failure ? readError(failure, 'Não foi possível enviar ao ERP.') : '',
        reset: () => {
            confirm.reset()
            retry.reset()
        },
    }
}
