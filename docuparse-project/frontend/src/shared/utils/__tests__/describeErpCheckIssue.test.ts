import { describe, expect, it } from 'vitest'
import { describeApiCode, describeErpCheckIssue } from '../errorMessages'

const CODES = [
    'condominium_missing',
    'condominium_not_linked',
    'account_not_linked',
    'account_missing',
    'account_outside_chart',
    'supplier_tax_id_invalid',
    'amount_missing',
    'due_date_missing',
    'amounts_diverge',
    'document_not_supported',
    'covered_by_invoice',
]

describe('describeErpCheckIssue', () => {
    it('tem uma mensagem própria para cada código da conferência', () => {
        const generic = describeErpCheckIssue({ code: 'codigo_desconhecido' })
        const messages = CODES.map((code) => describeErpCheckIssue({ code }))
        for (const message of messages) expect(message).not.toBe(generic)
        expect(new Set(messages).size).toBe(CODES.length)
    })

    it('diferencia o vencimento do boleto do processo de pagamento da nota', () => {
        expect(describeErpCheckIssue({ code: 'due_date_missing', fix: 'fields' })).toMatch(/Preencha o vencimento/)
        expect(describeErpCheckIssue({ code: 'due_date_missing', fix: 'payment_process' })).toMatch(
            /processo de pagamento/,
        )
    })

    it('diz que a ligação com o Superlógica não é campo do documento', () => {
        expect(describeErpCheckIssue({ code: 'condominium_not_linked' })).toMatch(/não é um campo do documento/)
        expect(describeErpCheckIssue({ code: 'account_not_linked' })).toMatch(/não é um campo do documento/)
    })

    it('nunca promete que o ERP vai aceitar', () => {
        for (const code of CODES) expect(describeErpCheckIssue({ code })).not.toMatch(/aceit|garant/i)
    })

    it('traduz o código de documento travado e cai num texto genérico para o resto', () => {
        expect(describeApiCode('document_locked')).toMatch(/rejeitado ou enviado ao ERP/)
        expect(describeApiCode('outro')).toBe('Algo deu errado. Tente novamente.')
    })
})
