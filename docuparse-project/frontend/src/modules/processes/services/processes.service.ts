import { z } from 'zod'
import { api } from '../../../shared/lib/http'

/** Resposta 202 de `POST /documents/:id/retry/:step` (AR-31): o job enfileirado. */
export const retryStepAcceptedSchema = z.object({
    job_id: z.number(),
    status: z.string(),
    step: z.string(),
    document_id: z.string(),
})

export type RetryStepAccepted = z.infer<typeof retryStepAcceptedSchema>

/** Etapas que o backend aceita repetir (RETRYABLE_STEPS no core). */
export type RetryableStepKey = 'ocr' | 'extraction'

/**
 * Enfileira de novo uma etapa da ingestão (com `force`, roda mesmo com resultado
 * gravado). 409 quando já há OCR ou extração em andamento para o documento.
 */
export async function retryProcessStep(documentId: string, step: RetryableStepKey): Promise<RetryStepAccepted> {
    const response = await api.post<unknown>(`/documents/${documentId}/retry/${step}`)
    return retryStepAcceptedSchema.parse(response.data)
}
