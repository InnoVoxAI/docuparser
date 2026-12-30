---
title: Aprovação automática de documentos e pagamentos
type: note
permalink: docuparser/features/aprovacao-automatica-de-documentos-e-pagamentos
tags:
- validacao
- pagamentos
- aprovacao-automatica
---

# Aprovação automática de documentos e pagamentos

Sessão de 2026-12-12, branch `dev`, ainda sem commit e sem deploy.

## O que é
- [decisão] Um checkbox "Aprovação automática" por tenant (não por documento), o de documentos na barra da Visão Geral de Processos (página inicial, ao lado de "Novo processo"; saiu de `/validation` a pedido do usuário em 2026-12-12) e o de pagamentos na tela de Pagamentos. Fica em `ApprovalSettings` (singleton por schema, `documents/models.py`, migration `0022_approval_settings`), com `auto_approve_documents` e `auto_approve_payments`, os dois desligados por padrão
- [decisão] Critério: confiança geral da extração (`ExtractionResult.confidence`) ≥ `AUTO_APPROVAL_MIN_CONFIDENCE` = 0.9, fixa no código. O usuário escolheu a confiança geral, e não a menor confiança por campo
- [cuidado] Essa "confiança geral" é a fração de campos obrigatórios preenchidos (`backend-ocr/domain/llm_extractor.py::_calculate_confidence`), não a certeza do modelo. Um documento com tudo preenchido mas lido errado chega a 100%
- [decisão] Pagamentos não têm confiança própria: um processo `AUTOMATIC` (sugerido pelo matching) `PENDING` é confirmado quando a nota e todos os boletos já estão aprovados (APPROVED ou adiante, no ERP) e cada um tem confiança ≥ 0.9. Os processos `MANUAL` sempre esperam o operador
- [decisão] Vale só para o que chega depois: ligar a opção não aprova a fila que já existe

## Como funciona
- `documents/services/auto_approval.py`: `auto_approve_document` (trava com `lock_expecting(VALIDATION_PENDING)`, grava `ValidationDecision` e passa a APPROVED, depois chama `prepare_after_approval` fora da transação) e `auto_confirm_payments` (reusa `confirm_process`)
- Quem assina: o usuário de sistema `aprovacao-automatica` (inativo, sem senha), criado sob demanda. A nota da decisão diz a confiança
- Ganchos: no fim de `auto_extract_after_ocr` (classificação → aprovação do documento → matching → confirmação de pagamentos) e na aprovação manual (`_validation_decision_body`), porque ela pode ser a última pendência de um processo
- A extração manual (`document_langextract_view`) não aprova sozinha: o operador está na tela
- Em sandbox/live o ERP continua pedindo a confirmação do analista: a aprovação automática não envia nada ao Superlógica sozinha
- API: `GET/PATCH /api/v1/settings/approval`. Ler pede `inbox.view`, mudar pede `documents.validate`. Devolve também `min_confidence`
- Front: `AutoApprovalToggle` e `useApprovalSettings` em `modules/settings` (exportados pelo barrel), usados em `ProcessOverviewView` (variante `inline`: só o checkbox, explicação como dica e `aria-describedby`) e `PaymentsView` (variante `card`, padrão)

## Testes
- Backend: `documents/tests/test_auto_approval.py` (15)
- Front: `modules/settings/__tests__/AutoApprovalToggle.test.tsx` (3)
- UI testada no Chrome (2026-12-12, tenant `demo` local): os dois checkboxes salvam e sobrevivem ao reload, são independentes (o PATCH manda só o campo do checkbox), e um documento aprovado automaticamente aparece com a etapa Validação concluída. A decisão fica assinada por `aprovacao-automatica` com a nota da confiança

Relacionado: [[models.edit permission enforced on schema-layout-settings endpoints]]
