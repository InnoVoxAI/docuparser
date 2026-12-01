import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { OcrIncompleteAlert } from '../components/OcrIncompleteAlert'
import { formatOcrPageLabel, getOcrIncompleteness } from '../ocrCompleteness'
import type { Document, OcrMetadata } from '../types'

function doc(ocr_metadata?: OcrMetadata | Record<string, unknown>): Document {
    return {
        id: 'doc-1',
        status: 'EXTRACTION_COMPLETED',
        channel: 'manual',
        original_filename: 'escaneado.pdf',
        content_type: 'application/pdf',
        active_field_version_number: null,
        extraction_result: null,
        ocr_metadata: ocr_metadata as OcrMetadata | undefined,
    }
}

describe('getOcrIncompleteness (AR-89)', () => {
    it('devolve null sem completeness (engine que não mede)', () => {
        expect(getOcrIncompleteness(doc({ engine_used: 'docling' }))).toBeNull()
        expect(getOcrIncompleteness(doc())).toBeNull()
        expect(getOcrIncompleteness(null)).toBeNull()
    })

    it('devolve null com texto completo', () => {
        const metadata = {
            completeness: { complete: true, pages_total: 2, pages_failed: [], pages_truncated: [] },
        }
        expect(getOcrIncompleteness(doc(metadata))).toBeNull()
    })

    it('lista páginas falhas e truncadas, ignorando valores inválidos', () => {
        const metadata = {
            completeness: { complete: false, pages_total: 5, pages_failed: ['page_2', 3, ''], pages_truncated: 'x' },
        }
        expect(getOcrIncompleteness(doc(metadata))).toEqual({ failedPages: ['page_2'], truncatedPages: [] })
    })

    it('formata o rótulo da página', () => {
        expect(formatOcrPageLabel('page_12')).toBe('12')
        expect(formatOcrPageLabel('image_1')).toBe('image_1')
    })
})

describe('OcrIncompleteAlert (AR-89)', () => {
    it('não renderiza nada com texto completo', () => {
        const { container } = render(<OcrIncompleteAlert document={doc()} />)
        expect(container).toBeEmptyDOMElement()
    })

    it('mostra as páginas não lidas e lidas em parte', () => {
        const metadata = {
            completeness: {
                complete: false,
                pages_total: 6,
                pages_failed: ['page_2', 'page_5'],
                pages_truncated: ['page_4'],
            },
        }
        render(<OcrIncompleteAlert document={doc(metadata)} />)
        expect(screen.getByText('Texto do OCR incompleto')).toBeInTheDocument()
        expect(screen.getByText(/Páginas não lidas: 2, 5/)).toBeInTheDocument()
        expect(screen.getByText(/Página lida em parte:\s*4/)).toBeInTheDocument()
    })

    it('mostra aviso genérico quando nenhuma página vem listada', () => {
        const metadata = { completeness: { complete: false, pages_total: 1, pages_failed: [], pages_truncated: [] } }
        render(<OcrIncompleteAlert document={doc(metadata)} />)
        expect(screen.getByText(/Parte do documento pode não ter sido lida/)).toBeInTheDocument()
    })
})
