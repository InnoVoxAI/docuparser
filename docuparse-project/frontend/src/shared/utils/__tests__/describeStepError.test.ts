import { describe, expect, it } from 'vitest'
import { describeStepError } from '../errorMessages'

describe('describeStepError', () => {
    it('traduz o read timeout do langextract (AR-39)', () => {
        const message =
            "langextract-service: HTTPConnectionPool(host='docuparser-langextract', port=8091): Read timed out. (read timeout=120)"
        expect(describeStepError('PermanentServiceError', message)).toBe(
            'O serviço demorou demais para responder. Tente de novo.',
        )
    })

    it('traduz o PDF escaneado acima do limite de páginas (AR-37)', () => {
        const message =
            'backend-ocr HTTP 422: {"detail":"PDF escaneado com 170 páginas excede o limite de 30 páginas do OCR por imagem (OCR_MAX_SCANNED_PAGES)."}'
        expect(describeStepError('PermanentServiceError', message)).toMatch(/páginas demais/)
    })

    it('traduz heartbeat perdido, falha do LLM e serviço fora do ar', () => {
        expect(describeStepError('HeartbeatLost', 'lease expirado')).toMatch(/interrompido/)
        expect(
            describeStepError(
                'PermanentServiceError',
                'langextract-service HTTP 500: {"error":"llm_extraction_failed"}',
            ),
        ).toMatch(/modelo de linguagem/)
        expect(describeStepError('TransientServiceError', 'backend-ocr HTTP 503: x')).toMatch(/indisponível/)
    })

    it('cai numa mensagem genérica para erro desconhecido', () => {
        expect(describeStepError('ValueError', 'boom')).toBe('A etapa falhou. Veja os detalhes técnicos abaixo.')
        expect(describeStepError(null, null)).toBe('A etapa falhou. Veja os detalhes técnicos abaixo.')
    })
})
