---
title: Conferência do documento contra o Superlógica na caixa Classificação
type: note
permalink: docuparser/decisions/conferencia-do-documento-contra-o-superlogica-na-caixa-classificacao
tags:
- superlogica
- erp
- validacao
- frontend
- decisao
---

Implementado em 2026-12-12 sobre `dev` (base 8dcdf00), ainda sem commit. A caixa
"Classificação" do stepper da Visão Geral deixou de ser estática: mostra se o que foi
extraído pode virar despesa no Superlógica.

## Decisões do usuário

- **Correção de documento aprovado: trava estreitada, sem fluxo de reabrir.** Condomínio,
  conta e campos extraídos continuam editáveis enquanto nada foi ao ERP. Regra única em
  `documents/services/erp_flow.py` `corrections_allowed`: libera antes da decisão, aprovado
  sem tentativa, `pending_confirmation`, `dry_run` e falha não retentável. Trava em
  `REJECTED`, `ERP_INTEGRATION_REQUESTED` sem tentativa, `requested`, `sent` e falha
  retentável (o ERP pode ter aceitado; reenvia-se o mesmo conteúdo). Substitui o antigo
  `LOCKED_STATUSES` de `accounting/views.py`, que travava já no `APPROVED`. O
  `PUT /documents/<id>/fields`, que não tinha trava nenhuma, passou a usar a mesma regra.
  As três rotas devolvem 409 com `code: document_locked`.
- **Antes da aprovação a conferência aparece como aviso** na tela de Validação (não bloqueia
  o Aprovar, que vale para todo tipo de documento).

## Como funciona

- **Fonte das regras: `erp_export/draft.py` `build_draft`**, sem cópia no frontend.
  `ExportError` ganhou `fix` (`fields`, `condominium`, `ledger_account`, `erp_link`,
  `payment_process`, `none`), `fields`, `document_id` e `related_document_ids`
  (`location()`). Um erro da nota pode apontar para o boleto do processo: `document_id`
  é o do boleto. CNPJ/CPF da nota lista as duas alternativas.
- **`GET /documents/<id>/erp/check`** (`documents/services/erp_check.py`), permissão
  `inbox.view`: não exige aprovação, não grava, não cria `ERPIntegrationAttempt`, não chama
  o ERP (teste com `CaptureQueriesContext` só aceita SELECT). Devolve `status`
  `compliant`/`non_compliant`/`not_applicable` (`document_not_supported` e
  `covered_by_invoice`), `errors` com a localização, `summary` e `can_correct`.
- **Pipeline**: `build_pipeline_detail` roda a conferência só depois da aprovação. Step
  `classification` vira `OK` / `ERROR` / `SKIPPED` e traz `check`. `ERP_FAILED` continua
  `ERROR`. `GET /documents/<id>` traz `erp.can_correct` (o painel de classificação usa isso
  no lugar da lista de status).
- **Frontend**: `processes/processBoxes.ts` (derivação das caixas, fora do componente).
  Caixa com pendências é clicável ("Corrigir na validação") e abre o drawer de Validação.
  Conferida mostra "Dados conferidos", nunca "aceito pelo ERP". Na Validação,
  `useErpCheck` + `erpCheck.ts` destacam os campos (`ExtractedFieldCell` `error`,
  `aria-invalid`), apontam condomínio/conta no `ClassificationReviewPanel` e listam tudo em
  `ErpCheckNotice`. Problemas de boleto ligado ficam só no aviso (o drawer não troca de
  documento: a seleção é global no `AppLayout`). Mensagens por código em
  `shared/utils/errorMessages.ts` (`describeErpCheckIssue`, `describeApiCode`).
- **Drawer não fecha mais ao salvar correção**: `ValidationView` ganhou `onCorrected`
  (campos, condomínio, conta). Antes, qualquer salvamento fechava o drawer da Visão Geral.
  A decisão (aprovar/rejeitar) continua fechando.

## Fora de escopo

Fornecedor cadastrado no Superlógica e duplicidade exigem chamada ao ERP: ficam no envio
(conector). Nenhum texto da tela promete que o ERP vai aceitar.

Relacionadas: [[Escrita no Superlógica - conector com travas]],
[[Revisão e override da conta classificada na tela de validação]],
[[Processo de pagamento agrupando NF e boletos (PaymentProcess)]].
