import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { ExtractedFieldCell } from '../components/ExtractedFieldCell'

const row = { name: 'cnpj_fornecedor', value: '111', confidence: 0.9 }

describe('ExtractedFieldCell', () => {
    it('sem erro não marca o campo', () => {
        render(<ExtractedFieldCell row={row} onChangeValue={vi.fn()} onRemove={vi.fn()} />)
        expect(screen.getByDisplayValue('111')).not.toHaveAttribute('aria-invalid')
    })

    it('destaca o campo apontado e liga a mensagem ao input', () => {
        render(
            <ExtractedFieldCell row={row} onChangeValue={vi.fn()} onRemove={vi.fn()} error="CNPJ inválido. Corrija." />,
        )
        const input = screen.getByDisplayValue('111')
        expect(input).toHaveAttribute('aria-invalid', 'true')
        expect(input).toHaveAccessibleDescription('CNPJ inválido. Corrija.')
    })
})
