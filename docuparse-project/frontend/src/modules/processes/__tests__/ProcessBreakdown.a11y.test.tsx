import { render, screen } from '@testing-library/react'
import { axe } from 'vitest-axe'
import { describe, expect, it, vi } from 'vitest'
import { ProcessBreakdown } from '../components/ProcessBreakdown'
import type { ProcessPipeline, ProcessStep, StepStatus } from '../types'

function pipeline(statuses: Partial<Record<ProcessStep['key'], StepStatus>> = {}): ProcessPipeline {
    const base: ProcessStep[] = [
        { key: 'register', label: 'Registro', status: 'OK', retryable: false, executions: [] },
        { key: 'ocr', label: 'OCR', status: 'PENDING', retryable: true, executions: [] },
        { key: 'extraction', label: 'Extração', status: 'PENDING', retryable: true, executions: [] },
        { key: 'validation_decision', label: 'Validação', status: 'PENDING', retryable: false, executions: [] },
        { key: 'classification', label: 'Classificação', status: 'PENDING', retryable: false, executions: [] },
    ]
    return {
        document_id: 'd1',
        original_filename: 'doc.pdf',
        steps: base.map((step) => ({ ...step, status: statuses[step.key] ?? step.status })),
    }
}

describe('ProcessBreakdown - acessibilidade', () => {
    it('não tem violações num processo ainda na fila', async () => {
        const { container } = render(
            <ProcessBreakdown pipeline={pipeline()} onOpenLogs={vi.fn()} onOpenValidation={vi.fn()} />,
        )
        await screen.findByText('Em fila')
        expect(await axe(container)).toHaveNoViolations()
    })

    it('expõe "Ingestão" como botão quando há erro e chama onOpenLogs', async () => {
        const onOpenLogs = vi.fn()
        const { container } = render(
            <ProcessBreakdown
                pipeline={pipeline({ ocr: 'ERROR' })}
                onOpenLogs={onOpenLogs}
                onOpenValidation={vi.fn()}
            />,
        )
        const button = await screen.findByRole('button', { name: /Ingestão/ })
        button.click()
        expect(onOpenLogs).toHaveBeenCalled()
        expect(await axe(container)).toHaveNoViolations()
    })

    it('mostra "Sem extração" clicável quando a extração foi pulada (AR-90)', async () => {
        const onOpenLogs = vi.fn()
        const { container } = render(
            <ProcessBreakdown
                pipeline={pipeline({ ocr: 'OK', extraction: 'SKIPPED' })}
                onOpenLogs={onOpenLogs}
                onOpenValidation={vi.fn()}
            />,
        )
        const button = await screen.findByRole('button', { name: /Ingestão/ })
        expect(button).toHaveTextContent('Sem extração')
        expect(button).toHaveTextContent('Ver o motivo')
        button.click()
        expect(onOpenLogs).toHaveBeenCalled()
        expect(screen.queryByRole('button', { name: /Validação/ })).not.toBeInTheDocument()
        expect(await axe(container)).toHaveNoViolations()
    })

    it('mostra a ingestão em andamento, e não em erro, com um retry na fila (AR-91)', async () => {
        const data = pipeline({ ocr: 'OK', extraction: 'ERROR' })
        data.steps = data.steps.map((step) =>
            step.key === 'extraction'
                ? {
                      ...step,
                      active_job: {
                          id: 7,
                          status: 'queued',
                          attempts: 0,
                          max_attempts: 5,
                          created_at: new Date().toISOString(),
                          triggered_by: 'operator',
                      },
                  }
                : step,
        )
        render(<ProcessBreakdown pipeline={data} onOpenLogs={vi.fn()} onOpenValidation={vi.fn()} />)
        expect(await screen.findByLabelText('Ingestão: Em andamento')).toBeInTheDocument()
        expect(screen.queryByRole('button', { name: /Ingestão/ })).not.toBeInTheDocument()
    })

    it('expõe "Validação" como botão quando aguarda decisão humana', async () => {
        const onOpenValidation = vi.fn()
        render(
            <ProcessBreakdown
                pipeline={pipeline({ ocr: 'OK', extraction: 'OK' })}
                onOpenLogs={vi.fn()}
                onOpenValidation={onOpenValidation}
            />,
        )
        const button = await screen.findByRole('button', { name: /Validação/ })
        button.click()
        expect(onOpenValidation).toHaveBeenCalled()
    })

    it('nunca mostra "Classificação" como concluída, mesmo com validação aprovada', async () => {
        render(
            <ProcessBreakdown
                pipeline={pipeline({ ocr: 'OK', extraction: 'OK', validation_decision: 'OK' })}
                onOpenLogs={vi.fn()}
                onOpenValidation={vi.fn()}
            />,
        )
        const classificationItem = (await screen.findByText('Classificação')).closest('li')
        expect(classificationItem).not.toBeNull()
        // "em andamento" (validação aprovada, processo agora nessa etapa) —
        // e nunca "Concluído", que era o bug.
        expect(classificationItem).toHaveTextContent('Em andamento')
        expect(classificationItem).not.toHaveTextContent('Concluído')
    })
})

describe('ProcessBreakdown - caixa Classificação', () => {
    function approved(status: StepStatus, check: ProcessStep['check']): ProcessPipeline {
        const data = pipeline({ ocr: 'OK', extraction: 'OK', validation_decision: 'OK' })
        data.steps = data.steps.map((step) => (step.key === 'classification' ? { ...step, status, check } : step))
        return data
    }

    it('com pendências vira botão que abre a validação', async () => {
        const onOpenValidation = vi.fn()
        const { container } = render(
            <ProcessBreakdown
                pipeline={approved('ERROR', { status: 'non_compliant', errors: [{ code: 'amount_missing' }] })}
                onOpenLogs={vi.fn()}
                onOpenValidation={onOpenValidation}
            />,
        )
        const button = await screen.findByRole('button', { name: /Classificação/ })
        expect(button).toHaveTextContent('1 pendência')
        expect(button).toHaveTextContent('Corrigir na validação')
        button.click()
        expect(onOpenValidation).toHaveBeenCalled()
        expect(await axe(container)).toHaveNoViolations()
    })

    it('conferida não é clicável e não diz que o ERP aceitou', async () => {
        render(
            <ProcessBreakdown
                pipeline={approved('OK', { status: 'compliant', errors: [] })}
                onOpenLogs={vi.fn()}
                onOpenValidation={vi.fn()}
            />,
        )
        expect(await screen.findByLabelText('Classificação: Dados conferidos')).toBeInTheDocument()
        expect(screen.queryByRole('button', { name: /Classificação/ })).not.toBeInTheDocument()
    })
})

describe('ProcessBreakdown - caixa Match de pagamento', () => {
    const ingested = () => pipeline({ ocr: 'OK', extraction: 'OK' })

    it('com match vira botão que abre os documentos', async () => {
        const onOpenMatch = vi.fn()
        const { container } = render(
            <ProcessBreakdown
                pipeline={ingested()}
                match={{
                    status: 'CONFIRMED',
                    invoice: { id: 'd1', original_filename: 'doc.pdf' },
                    boletos: [{ id: 'b1' }],
                }}
                onOpenLogs={vi.fn()}
                onOpenValidation={vi.fn()}
                onOpenMatch={onOpenMatch}
            />,
        )
        const button = await screen.findByRole('button', { name: /Match de pagamento/ })
        expect(button).toHaveTextContent('Processo confirmado')
        expect(button).toHaveTextContent('Ver documentos')
        button.click()
        expect(onOpenMatch).toHaveBeenCalled()
        expect(await axe(container)).toHaveNoViolations()
    })

    it('com erro na Classificação não é clicável, mesmo com match', async () => {
        const data = pipeline({ ocr: 'OK', extraction: 'OK', validation_decision: 'OK', classification: 'ERROR' })
        render(
            <ProcessBreakdown
                pipeline={data}
                match={{
                    status: 'CONFIRMED',
                    invoice: { id: 'd1', original_filename: 'doc.pdf' },
                    boletos: [{ id: 'b1' }],
                }}
                onOpenLogs={vi.fn()}
                onOpenValidation={vi.fn()}
            />,
        )
        expect(await screen.findByLabelText('Match de pagamento: Aguardando')).toBeInTheDocument()
        expect(screen.queryByRole('button', { name: /Match de pagamento/ })).not.toBeInTheDocument()
    })

    it('sem match fica carregando e não é clicável', async () => {
        render(<ProcessBreakdown pipeline={ingested()} match={null} onOpenLogs={vi.fn()} onOpenValidation={vi.fn()} />)
        expect(await screen.findByLabelText('Match de pagamento: Em andamento')).toBeInTheDocument()
        expect(screen.queryByRole('button', { name: /Match de pagamento/ })).not.toBeInTheDocument()
    })
})
