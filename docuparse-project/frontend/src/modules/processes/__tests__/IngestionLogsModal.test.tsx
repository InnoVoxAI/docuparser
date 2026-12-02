import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, renderHook, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { http, HttpResponse } from 'msw'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { server } from '../../../__tests__/mocks/server'
import { IngestionLogsModal } from '../components/IngestionLogsModal'
import { useRetryStepMutation } from '../hooks/useRetryStepMutation'
import type { ProcessPipeline } from '../types'

const OCR = '/api/ocr'
const permissions = vi.hoisted(() => ({ list: ['operations.access'] as string[] }))

vi.mock('../../auth', () => ({
    useAuth: () => ({ hasPermission: (code: string) => permissions.list.includes(code) }),
}))

const TIMEOUT =
    "langextract-service: HTTPConnectionPool(host='docuparser-langextract', port=8091): Read timed out. (read timeout=120)"

function pipeline(extractionStatus: 'ERROR' | 'OK' = 'ERROR'): ProcessPipeline {
    return {
        document_id: 'doc-1',
        original_filename: 'nf-mirage.pdf',
        steps: [
            {
                key: 'ocr',
                label: 'Ingestão (OCR)',
                status: 'OK',
                retryable: true,
                executions: [],
            },
            {
                key: 'extraction',
                label: 'Ingestão (extração)',
                status: extractionStatus,
                retryable: true,
                executions: [
                    {
                        task_id: 't1',
                        attempt: 1,
                        status: extractionStatus,
                        duration_ms: 120000,
                        error_type: extractionStatus === 'ERROR' ? 'PermanentServiceError' : null,
                        error_message: extractionStatus === 'ERROR' ? TIMEOUT : null,
                        created_at: new Date().toISOString(),
                        run_name: 'document_processing',
                        triggered_by: null,
                        payload: {},
                    },
                ],
            },
        ],
    }
}

function wrapper({ children }: { children: ReactNode }) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

function renderModal(data: ProcessPipeline) {
    return render(<IngestionLogsModal pipeline={data} onClose={() => undefined} />, { wrapper })
}

describe('IngestionLogsModal (AR-39)', () => {
    beforeEach(() => {
        permissions.list = ['operations.access']
    })

    it('mostra mensagem legível e guarda o erro cru em "Detalhes técnicos"', () => {
        renderModal(pipeline())
        expect(screen.getByText('O serviço demorou demais para responder. Tente de novo.')).toBeInTheDocument()
        expect(screen.getByText('Detalhes técnicos')).toBeInTheDocument()
    })

    it('tenta a extração de novo e confirma o enfileiramento', async () => {
        let posted = false
        server.use(
            http.post(`${OCR}/documents/doc-1/retry/extraction`, () => {
                posted = true
                return HttpResponse.json(
                    { job_id: 7, status: 'queued', step: 'extraction', document_id: 'doc-1' },
                    { status: 202 },
                )
            }),
        )
        renderModal(pipeline())

        await userEvent.click(screen.getByRole('button', { name: /Tentar extração de novo/ }))

        expect(await screen.findByText(/Nova extração enfileirada/)).toBeInTheDocument()
        expect(posted).toBe(true)
    })

    it('mostra o motivo do 409 quando já há execução em andamento', async () => {
        server.use(
            http.post(`${OCR}/documents/doc-1/retry/extraction`, () =>
                HttpResponse.json({ detail: 'Já existe uma execução em andamento.' }, { status: 409 }),
            ),
        )
        renderModal(pipeline())

        await userEvent.click(screen.getByRole('button', { name: /Tentar extração de novo/ }))

        expect(await screen.findByText('Já existe uma execução em andamento.')).toBeInTheDocument()
    })

    it('esconde o botão sem operations.access', () => {
        permissions.list = ['inbox.view']
        renderModal(pipeline())
        expect(screen.queryByRole('button', { name: /Tentar extração de novo/ })).not.toBeInTheDocument()
    })

    it('esconde o botão quando a extração não está em erro', () => {
        renderModal(pipeline('OK'))
        expect(screen.queryByRole('button', { name: /Tentar extração de novo/ })).not.toBeInTheDocument()
    })

    it('mostra nome e id do documento no cabeçalho (AR-91)', () => {
        renderModal(pipeline())
        expect(screen.getByText('nf-mirage.pdf')).toBeInTheDocument()
        expect(screen.getByText('ID doc-1')).toBeInTheDocument()
    })

    it('com retry na fila, mostra a faixa, marca o erro como anterior e esconde o botão (AR-91)', () => {
        const data = pipeline()
        data.steps[1] = {
            ...data.steps[1],
            active_job: {
                id: 7,
                status: 'queued',
                attempts: 0,
                max_attempts: 5,
                created_at: new Date().toISOString(),
                triggered_by: 'operator',
            },
        }
        renderModal(data)
        expect(screen.getByRole('status')).toHaveTextContent('Nova tentativa de ingestão (extração) na fila')
        expect(screen.getByText(/tentativa 1 \(erro, tentativa anterior\)/)).toBeInTheDocument()
        expect(screen.queryByRole('button', { name: /Tentar extração de novo/ })).not.toBeInTheDocument()
    })

    it('mostra o motivo da extração pulada e permite tentar de novo (AR-90)', () => {
        const data = pipeline('OK')
        data.steps[1] = {
            ...data.steps[1],
            status: 'SKIPPED',
            executions: [
                {
                    ...data.steps[1].executions[0],
                    payload: { outcome: 'skipped_no_schema', layout: null, document_type: 'digital_pdf' },
                },
            ],
        }
        renderModal(data)
        expect(screen.getByText(/tentativa 1 \(sem extração\)/)).toBeInTheDocument()
        expect(
            screen.getByText(/Nenhum schema de extração configurado para este documento \(tipo digital_pdf\)/),
        ).toBeInTheDocument()
        expect(screen.getByRole('button', { name: /Tentar extração de novo/ })).toBeInTheDocument()
    })

    it('numera as tentativas pela ordem na etapa e marca o erro superado pelo retry (AR-97)', () => {
        const data = pipeline('OK')
        const failed = data.steps[1].executions[0]
        data.steps[1] = {
            ...data.steps[1],
            status: 'OK',
            executions: [
                // Cada retry manual cria um job novo: as duas execuções vêm com attempt 1.
                { ...failed, task_id: 't2', status: 'OK', created_at: '2026-12-02T10:05:00Z' },
                {
                    ...failed,
                    task_id: 't1',
                    status: 'ERROR',
                    error_type: 'PermanentServiceError',
                    error_message: 'Connection reset by peer',
                    created_at: '2026-12-02T10:00:00Z',
                },
            ],
        }
        renderModal(data)
        expect(screen.getByText(/tentativa 2 \(sucesso\)/)).toBeInTheDocument()
        expect(screen.getByText(/tentativa 1 \(erro, tentativa anterior\)/)).toBeInTheDocument()
        expect(screen.queryByText(/\(erro\)/)).not.toBeInTheDocument()
    })
})

describe('useRetryStepMutation', () => {
    it('chama o retry da etapa pedida', async () => {
        server.use(
            http.post(`${OCR}/documents/doc-9/retry/ocr`, () =>
                HttpResponse.json({ job_id: 1, status: 'queued', step: 'ocr', document_id: 'doc-9' }, { status: 202 }),
            ),
        )
        const { result } = renderHook(() => useRetryStepMutation('doc-9', 'ocr'), { wrapper })

        result.current.mutate()

        await waitFor(() => expect(result.current.isSuccess).toBe(true))
        expect(result.current.data?.step).toBe('ocr')
    })
})
