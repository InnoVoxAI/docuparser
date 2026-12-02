import { Alert } from '../../../shared/components'
import { formatOcrPageLabel, getOcrIncompleteness } from '../ocrCompleteness'
import type { Document } from '../types'

function pageList(labels: string[]): string {
    return labels.map(formatOcrPageLabel).join(', ')
}

/** AR-89: avisa que o texto do OCR está incompleto, para o revisor conferir os
 * campos no arquivo original. Não muda o status do documento. */
export function OcrIncompleteAlert({ document }: { document: Document }) {
    const incompleteness = getOcrIncompleteness(document)
    if (!incompleteness) return null
    const { failedPages, truncatedPages } = incompleteness

    return (
        <Alert tone="warning">
            <p className="font-medium">Texto do OCR incompleto</p>
            <ul className="mt-1 list-disc pl-5">
                {failedPages.length > 0 ? (
                    <li>
                        {failedPages.length === 1 ? 'Página não lida' : 'Páginas não lidas'}: {pageList(failedPages)}
                    </li>
                ) : null}
                {truncatedPages.length > 0 ? (
                    <li>
                        {truncatedPages.length === 1 ? 'Página lida em parte' : 'Páginas lidas em parte'}:{' '}
                        {pageList(truncatedPages)}
                    </li>
                ) : null}
                {failedPages.length === 0 && truncatedPages.length === 0 ? (
                    <li>Parte do documento pode não ter sido lida.</li>
                ) : null}
            </ul>
            <p className="mt-1">Os campos extraídos podem estar faltando ou errados. Confira no arquivo original.</p>
        </Alert>
    )
}
