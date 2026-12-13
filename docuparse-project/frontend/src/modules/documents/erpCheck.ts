import { describeErpCheckIssue } from '../../shared/utils'
import type { ErpCheck, ErpIssue } from './schemas/erp'

/** O que a tela de Validação destaca a partir da conferência do Superlógica. */
export interface ErpCheckHighlights {
    /** Mensagem por nome de campo extraído deste documento. */
    fieldErrors: Record<string, string>
    condominium: string
    account: string
    /** Todos os problemas que impedem o lançamento, para o aviso no topo. */
    issues: ErpIssue[]
}

const NONE: ErpCheckHighlights = { fieldErrors: {}, condominium: '', account: '', issues: [] }

/** O problema está em outro documento (um boleto do processo da nota)? */
export function isOnOtherDocument(issue: ErpIssue, documentId: string): boolean {
    return Boolean(issue.document_id) && issue.document_id !== documentId
}

/** Campos da tela que o problema aponta. Entre alternativas (CNPJ ou CPF), destaca as que existem. */
export function fieldsOnScreen(issue: ErpIssue, fieldNames: readonly string[]): string[] {
    return issue.fields.filter((name) => fieldNames.includes(name))
}

/**
 * Traduz a conferência em destaques: campos extraídos com erro, condomínio e conta.
 * Só destaca o que é deste documento; o que é de um boleto ligado fica no aviso.
 */
export function erpCheckHighlights(
    check: ErpCheck | null,
    documentId: string,
    fieldNames: readonly string[],
): ErpCheckHighlights {
    if (!check || check.status !== 'non_compliant') return NONE
    const issues = documentIssues(check)
    const result: ErpCheckHighlights = { fieldErrors: {}, condominium: '', account: '', issues }
    for (const issue of issues) {
        if (isOnOtherDocument(issue, documentId)) continue
        const message = describeErpCheckIssue(issue)
        if (issue.fix === 'condominium') result.condominium = message
        if (issue.fix === 'ledger_account') result.account = message
        if (issue.fix !== 'fields') continue
        for (const name of fieldsOnScreen(issue, fieldNames)) {
            result.fieldErrors[name] = result.fieldErrors[name] ? `${result.fieldErrors[name]} ${message}` : message
        }
    }
    return result
}

/** Falta só o processo de pagamento: não é pendência do documento, é o match. */
export const PAYMENT_PROCESS_MISSING = 'payment_process_missing'

/** Pendências do documento em si, sem a espera pelo match de pagamento. */
export function documentIssues(check: ErpCheck): ErpIssue[] {
    return check.errors.filter((issue) => issue.code !== PAYMENT_PROCESS_MISSING)
}

/** A despesa ainda espera o match confirmado em Pagamentos? */
export function awaitsPaymentProcess(check: ErpCheck): boolean {
    return check.errors.some((issue) => issue.code === PAYMENT_PROCESS_MISSING)
}

// Códigos cujo texto do backend traz o que a tela não sabe: o nome do boleto, os
// valores somados, o condomínio ou a conta.
const DETAIL_CODES = new Set([
    'amounts_diverge',
    'condominium_not_linked',
    'account_not_linked',
    'account_outside_chart',
])

/** Mostrar a mensagem do backend como detalhe do problema? */
export function showsBackendDetail(issue: ErpIssue, documentId: string): boolean {
    return isOnOtherDocument(issue, documentId) || DETAIL_CODES.has(issue.code)
}
