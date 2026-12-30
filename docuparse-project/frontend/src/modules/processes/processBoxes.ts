import type { PaymentMatch, ProcessPipeline, ProcessStep, StepKey } from './types'

export type BoxState = 'pending' | 'current' | 'done' | 'error' | 'rejected' | 'skipped' | 'attention'

export interface BoxModel {
    key: 'queue' | 'ingestion' | 'validation' | 'classification' | 'payment_match'
    label: string
    state: BoxState
    /** Caixa clicável? "Ingestão" em erro ou sem extração, "Validação" aguardando ação,
     * "Classificação" com pendências (volta à Validação para corrigir) e "Match de
     * pagamento" com match (abre a nota e os boletos lado a lado). */
    action: 'logs' | 'validate' | 'match' | null
    hint: string
    /** Substitui o texto padrão do estado (ex.: "Dados conferidos"). */
    stateText?: string
    /** Texto do convite ao clique. */
    actionText?: string
}

function stepByKey(steps: ProcessStep[]): Record<StepKey, ProcessStep | undefined> {
    return steps.reduce(
        (acc, step) => {
            acc[step.key] = step
            return acc
        },
        {} as Record<StepKey, ProcessStep | undefined>,
    )
}

/** Pendências do documento. Esperar o match de pagamento não é pendência dele. */
function pendingCount(step: ProcessStep | undefined): number {
    if (step?.check?.status !== 'non_compliant') return 0
    return step.check.errors.filter((error) => error.code !== 'payment_process_missing').length
}

/**
 * Caixa "Classificação": depois da aprovação, a conferência local contra o que o
 * Superlógica exige. "Dados conferidos" não promete que o ERP aceite: fornecedor e
 * duplicidade só ele confere no envio.
 */
export function classificationBox(classification: ProcessStep | undefined, validationDone: boolean): BoxModel {
    const base = { key: 'classification' as const, label: 'Classificação' }
    const pending = pendingCount(classification)
    if (classification?.status === 'ERROR') {
        return {
            ...base,
            state: 'error',
            action: 'validate',
            stateText: pending ? `${pending} ${pending === 1 ? 'pendência' : 'pendências'}` : 'Falha no ERP',
            actionText: pending ? 'Corrigir na validação' : 'Ver detalhes',
            hint: pending
                ? 'Há dados que o Superlógica exige e que não conferem. Clique para corrigir na validação.'
                : 'O envio ao ERP falhou. Clique para ver o motivo.',
        }
    }
    if (classification?.status === 'OK') {
        return {
            ...base,
            state: 'done',
            action: null,
            stateText: 'Dados conferidos',
            hint: 'Conferência local: os dados que o Superlógica exige estão preenchidos. Fornecedor e duplicidade só são conferidos no envio.',
        }
    }
    if (classification?.status === 'SKIPPED') {
        const covered = classification.check?.errors.some((error) => error.code === 'covered_by_invoice')
        return {
            ...base,
            state: 'skipped',
            action: null,
            stateText: 'Sem despesa própria',
            hint: covered
                ? 'A despesa deste boleto é lançada pela nota fiscal do processo de pagamento.'
                : 'Só nota fiscal e boleto geram despesa no ERP.',
        }
    }
    if (classification?.check?.status === 'awaiting_payment') {
        return {
            ...base,
            state: 'current',
            action: null,
            stateText: 'Aguardando match',
            hint: 'Dados conferidos. A despesa vai ao Superlógica pelo processo de pagamento, quando o match for confirmado em Pagamentos.',
        }
    }
    return {
        ...base,
        state: validationDone ? 'current' : 'pending',
        action: null,
        hint: 'Conferência dos dados exigidos pelo Superlógica, depois da validação.',
    }
}

/**
 * Caixa "Match de pagamento": se o documento já está num agrupamento de nota fiscal e
 * boletos. O casamento roda logo depois da extração; sem match, a caixa fica em
 * andamento (o par pode chegar depois). Com erro na Classificação a caixa não anda,
 * nem com match: o documento precisa ser corrigido antes. `match` é `undefined`
 * enquanto a consulta carrega e `null` sem match.
 */
export function paymentMatchBox(
    documentId: string,
    match: PaymentMatch | null | undefined,
    {
        ingestionDone,
        rejected,
        classificationError = false,
    }: { ingestionDone: boolean; rejected: boolean; classificationError?: boolean },
): BoxModel {
    const base = { key: 'payment_match' as const, label: 'Match de pagamento' }
    if (classificationError) {
        return {
            ...base,
            state: 'pending',
            action: null,
            hint: 'A classificação tem erro. Corrija o documento antes do match de pagamento.',
        }
    }
    if (match && match.status !== 'REJECTED') {
        const confirmed = match.status === 'CONFIRMED'
        const isInvoice = match.invoice.id === documentId
        const boletos = match.boletos.length
        const pair = isInvoice
            ? `Nota fiscal associada a ${boletos} ${boletos === 1 ? 'boleto' : 'boletos'}`
            : `Boleto associado à nota fiscal ${match.invoice.original_filename}`
        return {
            ...base,
            state: confirmed ? 'done' : 'attention',
            action: 'match',
            stateText: confirmed ? 'Processo confirmado' : 'Aguardando confirmação',
            actionText: 'Ver documentos',
            hint: confirmed
                ? `${pair}, num processo de pagamento confirmado. Clique para ver os documentos.`
                : `${pair}. O agrupamento espera confirmação em Pagamentos. Clique para ver os documentos.`,
        }
    }
    if (rejected) {
        return {
            ...base,
            state: 'pending',
            action: null,
            hint: 'Documento rejeitado na validação não entra no casamento de pagamentos.',
        }
    }
    return {
        ...base,
        state: ingestionDone ? 'current' : 'pending',
        action: null,
        hint: ingestionDone
            ? 'Nenhuma nota fiscal ou boleto associado a este documento ainda.'
            : 'Associação entre nota fiscal e boletos, depois da ingestão.',
    }
}

/** Traduz os steps técnicos do pipeline nas 5 caixas de negócio da Visão Geral:
 * Em fila → Ingestão → Validação → Classificação → Match de pagamento. */
export function deriveBoxes(pipeline: ProcessPipeline, match?: PaymentMatch | null): BoxModel[] {
    const byKey = stepByKey(pipeline.steps)
    const ocr = byKey.ocr
    const extraction = byKey.extraction
    const validation = byKey.validation_decision

    const ingestionStarted = Boolean(ocr && (ocr.status !== 'PENDING' || ocr.executions.length > 0))
    // Retry na fila ou rodando (AR-91): o erro anterior não é o estado atual.
    const ingestionActive = Boolean(ocr?.active_job || extraction?.active_job)
    const ingestionError = !ingestionActive && (ocr?.status === 'ERROR' || extraction?.status === 'ERROR')
    const ingestionDone = ocr?.status === 'OK' && extraction?.status === 'OK'
    // AR-90: OCR feito, extração terminada sem chamar o LLM (ex.: sem schema).
    const ingestionSkipped = !ingestionActive && ocr?.status === 'OK' && extraction?.status === 'SKIPPED'

    const queue: BoxModel = {
        key: 'queue',
        label: 'Em fila',
        state: ingestionStarted ? 'done' : 'current',
        action: null,
        hint: ingestionStarted ? 'Processo já retirado da fila.' : 'Processo aguardando início do processamento.',
    }

    let ingestionState: BoxState = 'pending'
    if (ingestionError) ingestionState = 'error'
    else if (ingestionSkipped) ingestionState = 'skipped'
    else if (ingestionActive) ingestionState = 'current'
    else if (ingestionDone) ingestionState = 'done'
    else if (ingestionStarted) ingestionState = 'current'
    const ingestion: BoxModel = {
        key: 'ingestion',
        label: 'Ingestão',
        state: ingestionState,
        action: ingestionError || ingestionSkipped ? 'logs' : null,
        hint: ingestionError
            ? 'Ocorreu um erro durante o processamento. Clique para ver os detalhes.'
            : ingestionSkipped
              ? 'O texto foi lido, mas nenhum campo foi extraído. Clique para ver o motivo.'
              : 'Leitura e interpretação do documento.',
    }

    let validationState: BoxState = 'pending'
    if (validation?.status === 'OK') validationState = 'done'
    else if (validation?.status === 'REJECTED') validationState = 'rejected'
    else if (validation?.status === 'PENDING' && ingestionDone) validationState = 'current'
    const validationBox: BoxModel = {
        key: 'validation',
        label: 'Validação',
        state: validationState,
        action: validationState === 'current' ? 'validate' : null,
        actionText: 'Revisar e decidir',
        hint:
            validationState === 'current'
                ? 'Aguardando validação humana. Clique para revisar os campos.'
                : validationState === 'rejected'
                  ? 'Processo rejeitado na validação.'
                  : 'Conferência humana dos dados extraídos.',
    }

    return [
        queue,
        ingestion,
        validationBox,
        classificationBox(byKey.classification, validation?.status === 'OK'),
        paymentMatchBox(pipeline.document_id, match, {
            ingestionDone,
            rejected: validation?.status === 'REJECTED',
            classificationError: byKey.classification?.status === 'ERROR',
        }),
    ]
}
