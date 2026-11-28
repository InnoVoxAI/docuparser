import { useMutation, useQueryClient } from '@tanstack/react-query'
import { retryProcessStep, type RetryableStepKey } from '../services/processes.service'
import { processKeys } from './queryKeys'

/** Pede a repetição de uma etapa da ingestão e recarrega a lista e o pipeline
 * (o pipeline volta a fazer polling enquanto a etapa estiver PENDING). */
export function useRetryStepMutation(documentId: string, step: RetryableStepKey) {
    const queryClient = useQueryClient()
    return useMutation({
        mutationFn: () => retryProcessStep(documentId, step),
        onSuccess: () => queryClient.invalidateQueries({ queryKey: processKeys.all }),
    })
}
