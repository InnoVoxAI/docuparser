export interface ApiError {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any -- FR-010: único `any` documentado do arquivo.
    response?: { status?: number; data?: any }
    code?: string
    message?: string
}

export function asApiError(error: unknown): ApiError {
    return (error ?? {}) as ApiError
}

export function readError(error: unknown, fallback: string): string {
    const e = asApiError(error)
    const backendMessage = e.response?.data?.detail || e.response?.data?.error
    if (backendMessage) {
        return backendMessage
    }
    if (e.response?.status === 401) {
        return 'Sessao expirada ou nao autenticada. Faca login novamente.'
    }
    if (e.code === 'ERR_NETWORK' || e.message === 'Network Error') {
        return `${fallback} Verifique se backend-core e backend-com estao rodando.`
    }
    return fallback
}

/**
 * Mensagem legível para a falha de uma etapa do pipeline (OCR/extração). O texto
 * técnico (`error_type: error_message`) continua disponível em "Detalhes técnicos".
 * A ordem importa: o primeiro padrão que bater vence.
 */
const STEP_ERROR_RULES: ReadonlyArray<{ test: RegExp; message: string }> = [
    {
        // AR-37: o backend-ocr recusa PDF escaneado acima de OCR_MAX_SCANNED_PAGES (HTTP 422).
        test: /excede o limite de \d+ p[áa]ginas/i,
        message: 'O PDF escaneado tem páginas demais para o OCR. Divida o arquivo e envie as partes.',
    },
    {
        test: /read timed out|readtimeout/i,
        message: 'O serviço demorou demais para responder. Tente de novo.',
    },
    {
        test: /heartbeatlost/i,
        message: 'O processamento foi interrompido no meio (o worker parou). Tente de novo.',
    },
    {
        // AR-67: o langextract devolve erro HTTP quando o LLM falha.
        test: /llm_extraction_failed/i,
        message: 'O modelo de linguagem não conseguiu extrair os campos. Tente de novo.',
    },
    {
        test: /transientserviceerror|connection ?(refused|reset|error|aborted)|max retries exceeded/i,
        message: 'O serviço estava indisponível. Tente de novo em alguns minutos.',
    },
]

export function describeStepError(errorType: string | null, errorMessage: string | null): string {
    const text = `${errorType ?? ''} ${errorMessage ?? ''}`
    const rule = STEP_ERROR_RULES.find(({ test }) => test.test(text))
    return rule ? rule.message : 'A etapa falhou. Veja os detalhes técnicos abaixo.'
}

/** Códigos de erro da API que a tela traduz (o `detail` do backend fica de fallback). */
const API_CODE_MESSAGES: Record<string, string> = {
    document_locked: 'O documento já foi rejeitado ou enviado ao ERP e não aceita mais alterações.',
}

export function describeApiCode(code: string): string {
    return API_CODE_MESSAGES[code] ?? 'Algo deu errado. Tente novamente.'
}

/**
 * Conferência local contra o Superlógica (GET /documents/:id/erp/check): o que o
 * analista precisa corrigir para cada código. O texto do backend (com o nome do
 * boleto ou os valores) aparece como detalhe. Nenhuma mensagem promete que o ERP
 * vai aceitar: fornecedor e duplicidade só ele confere no envio.
 */
const ERP_CHECK_MESSAGES: Record<string, string> = {
    condominium_missing: 'Defina o condomínio do documento.',
    condominium_not_linked:
        'O condomínio não está ligado ao Superlógica. Importe os cadastros do Superlógica e confirme a ligação; não é um campo do documento.',
    account_not_linked:
        'O plano de contas não está ligado ao Superlógica. Importe os cadastros do Superlógica; não é um campo do documento.',
    account_missing: 'Escolha a conta do plano de contas em Classificação contábil.',
    account_outside_chart: 'A conta escolhida não é do plano de contas do condomínio. Escolha outra conta.',
    supplier_tax_id_invalid: 'O CNPJ ou CPF do fornecedor está ausente ou é inválido. Corrija o campo destacado.',
    amount_missing: 'O valor está ausente. Preencha o campo de valor destacado.',
    due_date_missing: 'A data de vencimento está ausente. Preencha o vencimento.',
    payment_process_missing:
        'A despesa só vai ao Superlógica pelo processo de pagamento: confirme o match da nota fiscal com os boletos em Pagamentos.',
    'due_date_missing.payment_process':
        'A nota fiscal não traz vencimento. Confirme o processo de pagamento da nota com o boleto, em Pagamentos.',
    amounts_diverge: 'A soma dos boletos é diferente do valor da nota. Corrija o valor da nota ou os boletos.',
    document_not_supported: 'Só nota fiscal e boleto geram despesa no ERP.',
    covered_by_invoice: 'Este boleto faz parte de um processo de pagamento: a despesa é lançada pela nota fiscal.',
}

export interface ErpCheckIssueRef {
    code: string
    fix?: string
}

export function describeErpCheckIssue({ code, fix }: ErpCheckIssueRef): string {
    return (
        ERP_CHECK_MESSAGES[`${code}.${fix ?? ''}`] ??
        ERP_CHECK_MESSAGES[code] ??
        'Há um dado que o Superlógica exige e que não confere. Revise o documento.'
    )
}
