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
