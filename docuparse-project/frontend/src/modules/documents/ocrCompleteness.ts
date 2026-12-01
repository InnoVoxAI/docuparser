import type { Document } from './types'

/** Páginas que o OCR não leu (falha) ou leu só em parte (resposta truncada). */
export interface OcrIncompleteness {
    failedPages: string[]
    truncatedPages: string[]
}

function pageLabels(value: unknown): string[] {
    if (!Array.isArray(value)) return []
    return value.filter((item): item is string => typeof item === 'string' && item.length > 0)
}

/** "page_3" vira "3"; outros rótulos (ex.: "image_1") ficam como estão. */
export function formatOcrPageLabel(label: string): string {
    const match = /^page_(\d+)$/.exec(label)
    return match ? match[1] : label
}

/**
 * AR-89: lê `ocr_metadata.completeness` do detalhe do documento. Devolve `null`
 * quando o texto está completo ou quando o engine não mede (sem `completeness`).
 * O JSON vem do storage sem validação, por isso a checagem campo a campo.
 */
export function getOcrIncompleteness(document: Document | null | undefined): OcrIncompleteness | null {
    const completeness: unknown = document?.ocr_metadata?.completeness
    if (!completeness || typeof completeness !== 'object') return null
    const record = completeness as Record<string, unknown>
    if (record.complete !== false) return null
    const failedPages = pageLabels(record.pages_failed)
    const truncatedPages = pageLabels(record.pages_truncated)
    // complete=false sem nenhuma página listada ainda merece o aviso genérico.
    return { failedPages, truncatedPages }
}
