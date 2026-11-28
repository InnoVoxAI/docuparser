import { describe, expect, it } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from '../../../__tests__/mocks/server'
import { retryProcessStep } from '../services/processes.service'

const OCR = '/api/ocr'

describe('processes.service', () => {
    it('pede o retry da etapa no endpoint do AR-31 e valida o 202', async () => {
        let called = ''
        server.use(
            http.post(`${OCR}/documents/d1/retry/extraction`, ({ request }) => {
                called = new URL(request.url).pathname
                return HttpResponse.json(
                    { job_id: 42, status: 'queued', step: 'extraction', document_id: 'd1' },
                    { status: 202 },
                )
            }),
        )

        const accepted = await retryProcessStep('d1', 'extraction')

        expect(called).toBe(`${OCR}/documents/d1/retry/extraction`)
        expect(accepted.job_id).toBe(42)
    })

    it('rejeita resposta fora do contrato', async () => {
        server.use(http.post(`${OCR}/documents/d1/retry/ocr`, () => HttpResponse.json({ ok: true }, { status: 202 })))
        await expect(retryProcessStep('d1', 'ocr')).rejects.toThrow()
    })
})
