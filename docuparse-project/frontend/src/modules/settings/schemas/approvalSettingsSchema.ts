import { z } from 'zod'

/** Aprovação automática do tenant (`/settings/approval`). */
export const approvalSettingsSchema = z.object({
    auto_approve_documents: z.boolean(),
    auto_approve_payments: z.boolean(),
    /** Confiança mínima, de 0 a 1. Fixa no backend; a tela só a mostra. */
    min_confidence: z.number(),
})

export type ApprovalSettings = z.infer<typeof approvalSettingsSchema>

export type AutoApprovalKind = 'documents' | 'payments'

export const AUTO_APPROVAL_FIELD: Record<AutoApprovalKind, 'auto_approve_documents' | 'auto_approve_payments'> = {
    documents: 'auto_approve_documents',
    payments: 'auto_approve_payments',
}
