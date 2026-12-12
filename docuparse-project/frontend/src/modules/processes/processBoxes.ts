import type { ProcessPipeline, ProcessStep, StepKey } from './types'

export type BoxState = 'pending' | 'current' | 'done' | 'error' | 'rejected' | 'skipped'

export interface BoxModel {
    key: 'queue' | 'ingestion' | 'validation' | 'classification'
    label: string
    state: BoxState
    /** Caixa clicável? "Ingestão" em erro ou sem extração, "Validação" aguardando ação
     * e "Classificação" com pendências (volta à Validação para corrigir). */
    action: 'logs' | 'validate' | null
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

function pendingCount(step: ProcessStep | undefined): number {
    return step?.check?.status === 'non_compliant' ? step.check.errors.length : 0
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
    return {
        ...base,
        state: validationDone ? 'current' : 'pending',
        action: null,
        hint: 'Conferência dos dados exigidos pelo Superlógica, depois da validação.',
    }
}

/** Traduz os steps técnicos do pipeline nas 4 caixas de negócio da Visão Geral:
 * Em fila → Ingestão → Validação → Classificação. */
export function deriveBoxes(pipeline: ProcessPipeline): BoxModel[] {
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

    return [queue, ingestion, validationBox, classificationBox(byKey.classification, validation?.status === 'OK')]
}
