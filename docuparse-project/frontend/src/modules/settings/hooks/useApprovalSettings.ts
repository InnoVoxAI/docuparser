import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { readError } from '../../../shared/utils'
import { AUTO_APPROVAL_FIELD, type ApprovalSettings, type AutoApprovalKind } from '../schemas/approvalSettingsSchema'
import { fetchApprovalSettings, updateApprovalSettings } from '../services/approvalSettings.service'
import { settingsKeys } from './queryKeys'

/** Liga ou desliga a aprovação automática de documentos ou de pagamentos. */
export function useApprovalSettings(kind: AutoApprovalKind) {
    const queryClient = useQueryClient()
    const field = AUTO_APPROVAL_FIELD[kind]
    const query = useQuery({
        queryKey: settingsKeys.approval(),
        queryFn: fetchApprovalSettings,
        staleTime: 30_000,
    })
    const mutation = useMutation({
        mutationFn: (enabled: boolean) => updateApprovalSettings({ [field]: enabled }),
        onMutate: async (enabled) => {
            await queryClient.cancelQueries({ queryKey: settingsKeys.approval() })
            const previous = queryClient.getQueryData<ApprovalSettings>(settingsKeys.approval())
            if (previous) queryClient.setQueryData(settingsKeys.approval(), { ...previous, [field]: enabled })
            return { previous }
        },
        onError: (_error, _enabled, context) => {
            if (context?.previous) queryClient.setQueryData(settingsKeys.approval(), context.previous)
        },
        onSuccess: (data) => queryClient.setQueryData(settingsKeys.approval(), data),
    })
    return {
        enabled: query.data?.[field] ?? false,
        minConfidence: query.data?.min_confidence ?? 0.9,
        isLoading: query.isLoading,
        loadError: query.isError ? readError(query.error, 'Não foi possível carregar a aprovação automática.') : '',
        saving: mutation.isPending,
        saveError: mutation.isError ? readError(mutation.error, 'Não foi possível salvar a aprovação automática.') : '',
        setEnabled: (enabled: boolean) => mutation.mutate(enabled),
    }
}
