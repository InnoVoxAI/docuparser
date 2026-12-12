---
title: Caixa Match de pagamento na Visão Geral de Processos
type: note
permalink: docuparser/features/caixa-match-de-pagamento-na-visao-geral-de-processos
tags:
- pagamentos
- processos
- frontend
---

Implementado em 2026-12-12 sobre `dev` (base c18d60b), ainda sem commit. A linha expandida
da Visão Geral de Processos ganhou uma 5ª caixa, **"Match de pagamento"**, a última do
stepper (depois de Classificação). Ela mostra se o documento já está associado a outro
documento financeiro (nota fiscal ↔ boletos) sem ir a Pagamentos.

## Comportamento

- **Fonte:** só frontend. `GET /payment-processes?document_id=<id>` (filtro já existente,
  pega o documento como nota ou como boleto). Rejeitados são descartados; vale o
  `CONFIRMED`, senão o `PENDING` (`pickDocumentMatch`). Hook `useDocumentPaymentMatch`,
  chave `paymentKeys.byDocument`, invalidada junto com `paymentKeys.all` quando se decide um
  agrupamento.
- **Com match:** clicável. Confirmado = verde "Processo confirmado"; pendente = âmbar
  "Aguardando confirmação" (novo `BoxState` `attention`). O clique abre o
  `DocumentCompareDialog` de Pagamentos (nota e boletos lado a lado). O rodapé leva a
  Pagamentos; "Corrigir" abre o drawer de validação da própria Visão Geral (prop nova
  `onOpenValidation` do dialog).
- **Sem match:** o estado de carregamento que a Classificação tinha antes (spinner, "Em
  andamento") depois da ingestão, porque o casamento roda logo após a extração
  (`ocr_processor` → `run_payment_matching_safely`). Antes da ingestão e para documento
  rejeitado fica "Aguardando".
- **Erro na Classificação (pedido do usuário):** a caixa não anda. Fica "Aguardando", sem
  clique, mesmo que exista match.

## Onde

- `frontend/src/modules/processes/processBoxes.ts` → `paymentMatchBox`, `deriveBoxes(pipeline, match)`
- `frontend/src/modules/processes/components/ProcessRowDetail.tsx` → `PaymentMatchDialog`
- `frontend/src/modules/payments/hooks/usePaymentProcesses.ts`, `services/payments.service.ts`

## Limitação conhecida

Documento que não é nota nem boleto (sem campos de casamento) fica "Em andamento" para
sempre, porque a caixa não sabe o tipo. Ver [[Conferência do documento contra o Superlógica na caixa Classificação]].
