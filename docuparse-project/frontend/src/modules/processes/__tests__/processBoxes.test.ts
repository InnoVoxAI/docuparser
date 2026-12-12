import { describe, expect, it } from 'vitest'
import { classificationBox } from '../processBoxes'
import type { ProcessStep, StepErpCheck, StepStatus } from '../types'

function step(status: StepStatus, check: StepErpCheck | null = null): ProcessStep {
    return { key: 'classification', label: 'Classificação', status, retryable: false, executions: [], check }
}

describe('caixa Classificação', () => {
    it('aguarda enquanto a validação não foi aprovada', () => {
        const box = classificationBox(step('PENDING'), false)
        expect(box.state).toBe('pending')
        expect(box.action).toBeNull()
    })

    it('passa quando a conferência confere, sem prometer o aceite do ERP', () => {
        const box = classificationBox(step('OK', { status: 'compliant', errors: [] }), true)
        expect(box.state).toBe('done')
        expect(box.stateText).toBe('Dados conferidos')
        expect(box.action).toBeNull()
        expect(box.hint).toMatch(/Fornecedor e duplicidade só são conferidos no envio/)
    })

    it('mostra as pendências e leva de volta à validação', () => {
        const check: StepErpCheck = { status: 'non_compliant', errors: [{ code: 'amount_missing' }, { code: 'x' }] }
        const box = classificationBox(step('ERROR', check), true)
        expect(box.state).toBe('error')
        expect(box.action).toBe('validate')
        expect(box.stateText).toBe('2 pendências')
        expect(box.actionText).toBe('Corrigir na validação')
        expect(classificationBox(step('ERROR', { ...check, errors: [{ code: 'a' }] }), true).stateText).toBe(
            '1 pendência',
        )
    })

    it('uma falha no ERP com os dados conferidos também abre a validação', () => {
        const box = classificationBox(step('ERROR', { status: 'compliant', errors: [] }), true)
        expect(box.stateText).toBe('Falha no ERP')
        expect(box.action).toBe('validate')
    })

    it('documento sem despesa própria fica pulado com o motivo', () => {
        const covered = classificationBox(
            step('SKIPPED', { status: 'not_applicable', errors: [{ code: 'covered_by_invoice' }] }),
            true,
        )
        expect(covered.state).toBe('skipped')
        expect(covered.hint).toMatch(/nota fiscal do processo/)
        const other = classificationBox(
            step('SKIPPED', { status: 'not_applicable', errors: [{ code: 'document_not_supported' }] }),
            true,
        )
        expect(other.hint).toMatch(/Só nota fiscal e boleto/)
    })

    it('sem conferência (backend antigo) segue "em andamento" depois da aprovação', () => {
        expect(classificationBox(step('PENDING'), true).state).toBe('current')
    })
})
