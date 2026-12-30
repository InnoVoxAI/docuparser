import { describe, expect, it } from 'vitest'
import { erpCheckHighlights, fieldsOnScreen, isOnOtherDocument, showsBackendDetail } from '../erpCheck'
import type { ErpCheck, ErpIssue } from '../schemas/erp'

const DOC = 'nota-1'

function issue(overrides: Partial<ErpIssue>): ErpIssue {
    return {
        code: 'amount_missing',
        message: 'O documento está sem valor.',
        fix: 'fields',
        fields: [],
        document_id: DOC,
        related_document_ids: [],
        ...overrides,
    }
}

function check(errors: ErpIssue[], status: ErpCheck['status'] = 'non_compliant'): ErpCheck {
    return { document_id: DOC, kind: 'invoice', status, errors, summary: null, can_correct: true }
}

describe('erpCheckHighlights', () => {
    it('destaca entre CNPJ e CPF só os campos que existem na tela', () => {
        const result = erpCheckHighlights(
            check([issue({ code: 'supplier_tax_id_invalid', fields: ['cnpj_fornecedor', 'cpf_fornecedor'] })]),
            DOC,
            ['cnpj_fornecedor', 'valor_nota'],
        )
        expect(Object.keys(result.fieldErrors)).toEqual(['cnpj_fornecedor'])
        expect(result.fieldErrors.cnpj_fornecedor).toMatch(/CNPJ ou CPF/)
    })

    it('mapeia o valor de cada tipo de documento para o campo certo', () => {
        const invoice = erpCheckHighlights(check([issue({ fields: ['valor_nota'] })]), DOC, ['valor_nota'])
        expect(Object.keys(invoice.fieldErrors)).toEqual(['valor_nota'])
        const boleto = erpCheckHighlights(check([issue({ fields: ['valor_boleto', 'valor_documento'] })]), DOC, [
            'valor_documento',
        ])
        expect(Object.keys(boleto.fieldErrors)).toEqual(['valor_documento'])
    })

    it('não destaca na nota o campo de um boleto ligado; o problema fica no aviso', () => {
        const fromBoleto = issue({ fields: ['data_vencimento'], document_id: 'boleto-1', code: 'due_date_missing' })
        const result = erpCheckHighlights(check([fromBoleto]), DOC, ['data_vencimento'])
        expect(result.fieldErrors).toEqual({})
        expect(result.issues).toEqual([fromBoleto])
        expect(isOnOtherDocument(fromBoleto, DOC)).toBe(true)
        expect(showsBackendDetail(fromBoleto, DOC)).toBe(true)
    })

    it('aponta condomínio e conta para a classificação contábil', () => {
        const result = erpCheckHighlights(
            check([
                issue({ code: 'condominium_missing', fix: 'condominium' }),
                issue({ code: 'account_outside_chart', fix: 'ledger_account' }),
            ]),
            DOC,
            [],
        )
        expect(result.condominium).toMatch(/condomínio/)
        expect(result.account).toMatch(/plano de contas/)
    })

    it('ligação com o Superlógica e processo de pagamento não destacam campos', () => {
        const result = erpCheckHighlights(
            check([
                issue({ code: 'condominium_not_linked', fix: 'erp_link' }),
                issue({ code: 'due_date_missing', fix: 'payment_process' }),
            ]),
            DOC,
            ['data_vencimento'],
        )
        expect(result.fieldErrors).toEqual({})
        expect(result.condominium).toBe('')
        expect(result.issues).toHaveLength(2)
    })

    it('junta duas mensagens no mesmo campo', () => {
        const result = erpCheckHighlights(
            check([
                issue({ code: 'amount_missing', fields: ['valor_nota'] }),
                issue({ code: 'amounts_diverge', fields: ['valor_nota'], related_document_ids: ['b1'] }),
            ]),
            DOC,
            ['valor_nota'],
        )
        expect(result.fieldErrors.valor_nota).toMatch(/valor está ausente.*soma dos boletos/)
    })

    it('não destaca nada quando passa, quando não se aplica ou sem resultado', () => {
        const errors = [issue({ fields: ['valor_nota'] })]
        for (const value of [check([], 'compliant'), check(errors, 'not_applicable'), null]) {
            expect(erpCheckHighlights(value, DOC, ['valor_nota']).fieldErrors).toEqual({})
        }
    })

    it('fieldsOnScreen devolve vazio quando o campo nem foi extraído', () => {
        expect(fieldsOnScreen(issue({ fields: ['data_vencimento'] }), ['valor_boleto'])).toEqual([])
    })
})
