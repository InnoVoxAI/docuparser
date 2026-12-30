import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from '../../../__tests__/mocks/server'
import { AutoApprovalToggle } from '../components/AutoApprovalToggle'
import { renderSettingsPanel } from './renderSettingsPanel'

const URL = '/api/ocr/settings/approval'
const OFF = { auto_approve_documents: false, auto_approve_payments: false, min_confidence: 0.9 }

function mockMe(permissions: string[]) {
    server.use(
        http.get('/api/auth/me', () =>
            HttpResponse.json({ id: 'u1', name: 'User', email: 'u@docuparse.local', permissions }),
        ),
    )
}

describe('AutoApprovalToggle', () => {
    beforeEach(() => localStorage.setItem('access_token', 'tok'))

    it('liga a aprovação automática de documentos e envia só esse campo', async () => {
        mockMe(['inbox.view', 'documents.validate'])
        const saved: unknown[] = []
        server.use(
            http.get(URL, () => HttpResponse.json(OFF)),
            http.patch(URL, async ({ request }) => {
                const body = (await request.json()) as Record<string, boolean>
                saved.push(body)
                return HttpResponse.json({ ...OFF, ...body })
            }),
        )
        renderSettingsPanel(<AutoApprovalToggle kind="documents" />)

        const checkbox = await screen.findByRole('checkbox', { name: 'Aprovação automática' })
        expect(screen.getByText(/pelo menos 90%/)).toBeInTheDocument()
        await waitFor(() => expect(checkbox).toBeEnabled())
        expect(checkbox).not.toBeChecked()

        await userEvent.click(checkbox)

        await waitFor(() => expect(checkbox).toBeChecked())
        expect(saved).toEqual([{ auto_approve_documents: true }])
    })

    it('mostra o estado de pagamentos e desabilita para quem não valida', async () => {
        mockMe(['inbox.view'])
        server.use(http.get(URL, () => HttpResponse.json({ ...OFF, auto_approve_payments: true })))
        renderSettingsPanel(<AutoApprovalToggle kind="payments" />)

        const checkbox = await screen.findByRole('checkbox', { name: 'Aprovação automática' })
        await waitFor(() => expect(checkbox).toBeChecked())
        expect(checkbox).toBeDisabled()
        expect(screen.getByText(/montados à mão continuam esperando/)).toBeInTheDocument()
    })

    it('volta ao estado anterior e avisa quando a gravação falha', async () => {
        mockMe(['inbox.view', 'documents.validate'])
        server.use(
            http.get(URL, () => HttpResponse.json(OFF)),
            http.patch(URL, () => HttpResponse.json({ detail: 'Sem permissão.' }, { status: 403 })),
        )
        renderSettingsPanel(<AutoApprovalToggle kind="documents" />)

        const checkbox = await screen.findByRole('checkbox', { name: 'Aprovação automática' })
        await waitFor(() => expect(checkbox).toBeEnabled())
        await userEvent.click(checkbox)

        expect(await screen.findByRole('alert')).toHaveTextContent('Sem permissão.')
        expect(checkbox).not.toBeChecked()
    })
})
