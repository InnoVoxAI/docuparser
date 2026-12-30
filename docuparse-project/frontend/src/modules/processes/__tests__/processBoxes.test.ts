import { describe, expect, it } from 'vitest'
import { classificationBox, deriveBoxes, paymentMatchBox } from '../processBoxes'
import type { PaymentMatch, ProcessStep, StepErpCheck, StepStatus } from '../types'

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

    it('dados conferidos esperando o match não é pendência', () => {
        const waiting = classificationBox(
            step('PENDING', { status: 'awaiting_payment', errors: [{ code: 'payment_process_missing' }] }),
            true,
        )
        expect(waiting.state).toBe('current')
        expect(waiting.stateText).toBe('Aguardando match')
        expect(waiting.action).toBeNull()

        const broken = classificationBox(
            step('ERROR', {
                status: 'non_compliant',
                errors: [{ code: 'amount_missing' }, { code: 'payment_process_missing' }],
            }),
            true,
        )
        expect(broken.stateText).toBe('1 pendência')
    })

    it('sem conferência (backend antigo) segue "em andamento" depois da aprovação', () => {
        expect(classificationBox(step('PENDING'), true).state).toBe('current')
    })
})

describe('caixa Match de pagamento', () => {
    const match = (overrides: Partial<PaymentMatch> = {}): PaymentMatch => ({
        status: 'CONFIRMED',
        invoice: { id: 'nf1', original_filename: 'nota.pdf' },
        boletos: [{ id: 'b1' }, { id: 'b2' }],
        ...overrides,
    })
    const ingested = { ingestionDone: true, rejected: false }

    it('é a última caixa da Visão Geral', () => {
        const boxes = deriveBoxes({ document_id: 'nf1', original_filename: 'nota.pdf', steps: [] }, null)
        expect(boxes.map((box) => box.key)).toEqual([
            'queue',
            'ingestion',
            'validation',
            'classification',
            'payment_match',
        ])
    })

    it('com match confirmado fica concluída e clicável', () => {
        const box = paymentMatchBox('nf1', match(), ingested)
        expect(box.state).toBe('done')
        expect(box.action).toBe('match')
        expect(box.stateText).toBe('Processo confirmado')
        expect(box.hint).toMatch(/Nota fiscal associada a 2 boletos/)
    })

    it('com match pendente pede confirmação e também é clicável', () => {
        const box = paymentMatchBox('b1', match({ status: 'PENDING' }), ingested)
        expect(box.state).toBe('attention')
        expect(box.action).toBe('match')
        expect(box.stateText).toBe('Aguardando confirmação')
        expect(box.hint).toMatch(/Boleto associado à nota fiscal nota.pdf/)
    })

    it('sem match fica em andamento depois da ingestão, sem clique', () => {
        for (const value of [null, undefined]) {
            const box = paymentMatchBox('nf1', value, ingested)
            expect(box.state).toBe('current')
            expect(box.action).toBeNull()
        }
        expect(paymentMatchBox('nf1', match({ status: 'REJECTED' }), ingested).state).toBe('current')
    })

    it('não anda com erro na Classificação, nem com match', () => {
        const blocked = { ...ingested, classificationError: true }
        for (const value of [match(), null]) {
            const box = paymentMatchBox('nf1', value, blocked)
            expect(box.state).toBe('pending')
            expect(box.action).toBeNull()
            expect(box.hint).toMatch(/classificação tem erro/)
        }
    })

    it('aguarda antes da ingestão e não anda para documento rejeitado', () => {
        expect(paymentMatchBox('nf1', null, { ingestionDone: false, rejected: false }).state).toBe('pending')
        const rejected = paymentMatchBox('nf1', null, { ingestionDone: true, rejected: true })
        expect(rejected.state).toBe('pending')
        expect(rejected.hint).toMatch(/rejeitado/)
    })
})
