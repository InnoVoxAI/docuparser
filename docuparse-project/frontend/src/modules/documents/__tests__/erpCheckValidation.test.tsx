import { describe, expect, it, vi } from 'vitest'
import { act, renderHook, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { http, HttpResponse } from 'msw'
import { server } from '../../../__tests__/mocks/server'
import { renderWithQueryClient } from '../../../__tests__/utils'
import { ValidationView } from '../components/ValidationView'
import { useErpCheck } from '../hooks/useErp'
import type { Document } from '../types'

// Conferência contra o Superlógica na tela de Validação: destaca os campos, lista o que
// corrigir e se atualiza depois de salvar a correção, sem fechar a tela.
const OCR = '/api/ocr'
const docId = 'nota-check'
const CHECK_URL = `${OCR}/documents/${docId}/erp/check`

const invoice: Document = {
    id: docId,
    status: 'APPROVED',
    channel: 'manual',
    original_filename: 'nota.pdf',
    content_type: 'application/pdf',
    active_field_version_number: 1,
    extraction_result: {
        schema_id: 's',
        schema_version: 'v1',
        fields: {
            cnpj_fornecedor: { value: '111', confidence: 0.9 },
            valor_nota: { value: '1000,00', confidence: 0.9 },
        },
        confidence: 0.9,
        requires_human_validation: false,
    },
    condominium: { id: 'c1', name: 'Edifício Exemplo' },
    classification: null,
    erp: { can_correct: true },
}

const taxIdIssue = {
    code: 'supplier_tax_id_invalid',
    message: 'O CNPJ ou CPF do fornecedor está ausente ou é inválido.',
    fix: 'fields',
    fields: ['cnpj_fornecedor', 'cpf_fornecedor'],
    document_id: docId,
    related_document_ids: [],
}
const boletoIssue = {
    code: 'amount_missing',
    message: 'O boleto boleto-junho.pdf está sem valor.',
    fix: 'fields',
    fields: ['valor_boleto', 'valor_documento'],
    document_id: 'boleto-1',
    related_document_ids: [],
}
const accountIssue = {
    code: 'account_missing',
    message: 'O documento ainda não tem conta classificada.',
    fix: 'ledger_account',
    fields: [],
    document_id: docId,
    related_document_ids: [],
}

function check(status: string, errors: unknown[] = [], canCorrect = true) {
    return { document_id: docId, kind: 'invoice', status, errors, summary: null, can_correct: canCorrect }
}

function serveChecks(...bodies: ReturnType<typeof check>[]) {
    let calls = 0
    server.use(
        http.get(CHECK_URL, () => {
            const body = bodies[Math.min(calls, bodies.length - 1)]
            calls += 1
            return HttpResponse.json(body)
        }),
    )
    return () => calls
}

function renderView(props: { onValidated?: () => void; onCorrected?: () => void } = {}) {
    return renderWithQueryClient(
        <ValidationView
            selectedDocument={invoice}
            selectedDocumentId={docId}
            onValidated={props.onValidated ?? vi.fn()}
            onCorrected={props.onCorrected}
            onBackToInbox={vi.fn()}
        />,
    )
}

async function saveEditedField(user: ReturnType<typeof userEvent.setup>, current: string, typed: string) {
    const input = await screen.findByDisplayValue(current)
    await user.clear(input)
    await user.type(input, typed)
    await user.click(screen.getByRole('button', { name: /Salvar Alterações/i }))
    await user.click(screen.getByRole('button', { name: /^Salvar$/i }))
}

describe('Validação — conferência do Superlógica', () => {
    it('destaca o campo da nota e lista também o problema do boleto ligado', async () => {
        serveChecks(check('non_compliant', [taxIdIssue, boletoIssue]))
        renderView()

        const notice = await screen.findByRole('region', { name: 'Pendências para o Superlógica' })
        expect(within(notice).getByText(/CNPJ ou CPF do fornecedor/)).toBeInTheDocument()
        expect(within(notice).getByText(/boleto ligado a esta nota/)).toBeInTheDocument()
        expect(within(notice).getByText('O boleto boleto-junho.pdf está sem valor.')).toBeInTheDocument()

        const cnpj = await screen.findByDisplayValue('111')
        expect(cnpj).toHaveAttribute('aria-invalid', 'true')
        // O campo do boleto não existe nesta nota: nada destacado além do CNPJ.
        expect(screen.getByDisplayValue('1000,00')).not.toHaveAttribute('aria-invalid')
    })

    it('aponta a conta na classificação contábil', async () => {
        serveChecks(check('non_compliant', [accountIssue]))
        renderView()
        const panel = await screen.findByRole('region', { name: 'Classificação contábil' })
        expect(await within(panel).findByText(/Escolha a conta do plano de contas/)).toBeInTheDocument()
    })

    it('depois de salvar a correção refaz a conferência e não fecha a tela', async () => {
        const calls = serveChecks(check('non_compliant', [taxIdIssue]), check('compliant'))
        server.use(
            http.put(`${OCR}/documents/${docId}/fields`, () =>
                HttpResponse.json(
                    {
                        version_number: 2,
                        source_type: 'MANUAL_EDIT',
                        is_active: true,
                        previous_version_number: 1,
                        created_at: new Date().toISOString(),
                        created_by: 'op',
                        fields: {
                            cnpj_fornecedor: { value: '12345678000195', confidence: 1 },
                            valor_nota: { value: '1000,00', confidence: 1 },
                        },
                    },
                    { status: 201 },
                ),
            ),
        )
        const onValidated = vi.fn()
        const onCorrected = vi.fn()
        const user = userEvent.setup()
        renderView({ onValidated, onCorrected })
        await waitFor(() => expect(screen.getByDisplayValue('111')).toHaveAttribute('aria-invalid', 'true'))

        await saveEditedField(user, '111', '12345678000195')

        expect(await screen.findByText(/os dados que o Superlógica exige estão preenchidos/)).toBeInTheDocument()
        expect(screen.getByDisplayValue('12345678000195')).not.toHaveAttribute('aria-invalid')
        expect(calls()).toBe(2)
        expect(onCorrected).toHaveBeenCalledTimes(1)
        expect(onValidated).not.toHaveBeenCalled()
    })

    it('explica quando o documento já não aceita correção', async () => {
        serveChecks(check('non_compliant', [taxIdIssue], false))
        server.use(
            http.put(`${OCR}/documents/${docId}/fields`, () =>
                HttpResponse.json({ detail: 'travado', code: 'document_locked' }, { status: 409 }),
            ),
        )
        const user = userEvent.setup()
        renderView()
        expect(await screen.findByText(/não aceita mais correções aqui/)).toBeInTheDocument()

        await saveEditedField(user, '111', '222')
        expect(await screen.findByText(/não aceita mais alterações/)).toBeInTheDocument()
        expect(screen.queryByText(/atualizada por outro processo/)).not.toBeInTheDocument()
    })

    it('não mostra nada para documento que não gera despesa', async () => {
        const calls = serveChecks(check('not_applicable', [{ ...accountIssue, code: 'document_not_supported' }]))
        renderView()
        await waitFor(() => expect(calls()).toBe(1))
        expect(screen.queryByRole('region', { name: 'Pendências para o Superlógica' })).not.toBeInTheDocument()
        expect(screen.queryByText(/Conferência local/)).not.toBeInTheDocument()
    })
})

describe('useErpCheck', () => {
    it('busca a conferência e refaz depois de refresh', async () => {
        const calls = serveChecks(check('non_compliant', [taxIdIssue]), check('compliant'))
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
        const wrapper = ({ children }: { children: ReactNode }) => (
            <QueryClientProvider client={client}>{children}</QueryClientProvider>
        )
        const { result } = renderHook(() => useErpCheck(docId), { wrapper })
        await waitFor(() => expect(result.current.check?.status).toBe('non_compliant'))

        await act(() => result.current.refresh())
        await waitFor(() => expect(result.current.check?.status).toBe('compliant'))
        expect(calls()).toBe(2)
    })

    it('mostra um erro amigável quando a conferência falha', async () => {
        server.use(http.get(CHECK_URL, () => HttpResponse.json({}, { status: 500 })))
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
        const wrapper = ({ children }: { children: ReactNode }) => (
            <QueryClientProvider client={client}>{children}</QueryClientProvider>
        )
        const { result } = renderHook(() => useErpCheck(docId), { wrapper })
        await waitFor(() => expect(result.current.error).toBe('Não foi possível conferir o documento.'))
    })
})
