import { asApiError, readError } from '../../shared/utils'
import type { DocumentClassification, DocumentStatus } from './types'
import type { AccountSuggestion, LedgerAccount } from './schemas/classification'

/** Sem o `erp.can_correct` do backend: rejeitado ou já no ERP não muda mais. */
const LOCKED_STATUSES: readonly DocumentStatus[] = ['REJECTED', 'ERP_INTEGRATION_REQUESTED', 'ERP_SENT']

function canCorrectFromErp(erp: unknown): boolean | undefined {
    if (erp && typeof erp === 'object' && 'can_correct' in erp && typeof erp.can_correct === 'boolean') {
        return erp.can_correct
    }
    return undefined
}

/**
 * Condomínio e conta travados? O backend decide (`erp.can_correct`): aprovado e ainda
 * não enviado ao ERP continua corrigível; rejeitado, em envio ou enviado, não.
 */
export function isClassificationLocked(document: { status: DocumentStatus; erp?: unknown }): boolean {
    const canCorrect = canCorrectFromErp(document.erp)
    return canCorrect === undefined ? LOCKED_STATUSES.includes(document.status) : !canCorrect
}

/** Contas que recebem documentos: ativas e sem filhas (analíticas), em ordem de código. */
export function selectableAccounts(accounts: LedgerAccount[]): LedgerAccount[] {
    const parentIds = new Set(accounts.map((account) => account.parent_id).filter(Boolean))
    return accounts
        .filter((account) => account.is_active && !parentIds.has(account.id))
        .sort((a, b) => a.code.localeCompare(b.code, undefined, { numeric: true }))
}

export function accountLabel(account: { code: string; name: string }): string {
    return `${account.code} · ${account.name}`
}

/** De onde vem a sugestão e quantas vezes o fornecedor foi para esta conta. */
export function describeEvidence(suggestion: AccountSuggestion): string {
    if (suggestion.origin === 'manual' && suggestion.count === 0) return 'Regra cadastrada para este fornecedor'
    const base = `Usada em ${suggestion.count} de ${suggestion.total} lançamentos`
    if (suggestion.origin === 'manual') return `Regra cadastrada. ${base} do ERP`
    return suggestion.origin === 'learned' ? `${base}, com escolhas de analistas` : `${base} do ERP`
}

export function describeOrigin(classification: DocumentClassification): string {
    if (classification.origin === 'manual') {
        return classification.classified_by ? `Definida por ${classification.classified_by}` : 'Definida pelo operador'
    }
    return classification.reason ? `Sugerida automaticamente (${classification.reason})` : 'Sugerida automaticamente'
}

/** Erros de validação do DRF vêm por campo; mostra a primeira mensagem em vez do texto genérico. */
export function readClassificationError(error: unknown, fallback: string): string {
    const data = asApiError(error).response?.data
    for (const field of ['ledger_account_id', 'condominium_id']) {
        const messages: unknown = data?.[field]
        if (Array.isArray(messages) && typeof messages[0] === 'string') return messages[0]
    }
    return readError(error, fallback)
}
