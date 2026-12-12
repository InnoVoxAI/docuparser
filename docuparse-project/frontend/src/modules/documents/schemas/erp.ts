import { z } from 'zod'
import { ERP_STATES, type ErpState } from '../../../shared/utils'

const installmentSchema = z.object({ due_date: z.string(), amount: z.string() })

/** O que será lançado no ERP, montado pelo backend a partir do documento aprovado. */
export const erpSummarySchema = z.object({
    condominium: z.string(),
    supplier: z.string(),
    supplier_tax_id: z.string(),
    account: z.string(),
    amount: z.string(),
    installments: z.array(installmentSchema),
})

/** Um problema para lançar a despesa, com onde corrigir: um erro da nota pode vir
 * de um boleto do processo, por isso o documento vem junto dos campos. */
export const erpIssueSchema = z.object({
    code: z.string(),
    message: z.string(),
    fix: z.string().default('none'),
    fields: z.array(z.string()).default([]),
    document_id: z.string().default(''),
    related_document_ids: z.array(z.string()).default([]),
})

export const erpDetailSchema = z.object({
    state: z.enum(ERP_STATES),
    mode: z.string(),
    dry_run: z.boolean(),
    confirmation_required: z.boolean(),
    summary: erpSummarySchema.nullable(),
    errors: z.array(erpIssueSchema),
    reason: z.string(),
    code: z.string(),
    attempts: z.number(),
    max_attempts: z.number(),
    retryable: z.boolean(),
    exhausted: z.boolean(),
    can_retry: z.boolean(),
    next_retry_at: z.string().nullable(),
    external_id: z.string(),
    can_confirm: z.boolean(),
    // Condomínio, conta e campos ainda aceitam correção (nada foi enviado ao ERP).
    can_correct: z.boolean().optional(),
    // O backend diz se este usuário tem a permissão de enviar ao ERP.
    can_send: z.boolean(),
})

/** Conferência local contra o que a despesa do Superlógica exige (só leitura). */
export const erpCheckSchema = z.object({
    document_id: z.string(),
    kind: z.enum(['invoice', 'boleto']).nullable(),
    status: z.enum(['compliant', 'non_compliant', 'not_applicable']),
    errors: z.array(erpIssueSchema),
    summary: erpSummarySchema.nullable(),
    can_correct: z.boolean(),
})

export type { ErpState }
export type ErpIssue = z.infer<typeof erpIssueSchema>
export type ErpCheck = z.infer<typeof erpCheckSchema>
export type ErpSummary = z.infer<typeof erpSummarySchema>
export type ErpDetail = z.infer<typeof erpDetailSchema>
