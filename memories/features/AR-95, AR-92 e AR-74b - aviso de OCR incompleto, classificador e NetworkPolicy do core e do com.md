---
title: AR-95, AR-92 e AR-74b - aviso de OCR incompleto, classificador e NetworkPolicy
  do core e do com
type: note
permalink: docuparser/features/ar-95-ar-92-e-ar-74b-aviso-de-ocr-incompleto-classificador-e-network-policy-do-core-e-do-com
tags:
- architecture-review
- frontend
- ocr
- k8s
---

Feitos na 32ª sessão (2026-12-01), em `dev`, sem commit e sem deploy. Detalhes em `docs/architecture-review-2026-11/work_in_progress.md`.

## Observações
- [feature] AR-95: `OcrIncompleteAlert` no topo do `ValidationDecisionPanel` lê `ocr_metadata.completeness` (páginas `page_N` → `N`); só aparece com `complete: false`. Novo tom `warning` (âmbar) no `Alert` compartilhado #frontend
- [bug] AR-92: escaneado limpo (txtblocks=0, nenhuma página image_like) caía no `return CLASS_DIGITAL_PDF` final de `_classify_pdf`. Agora `text_chars_total < 40` → `scanned_image` antes desse return #ocr
- [fato] `tests/docs/nf/pdf/NF 9 COND EDF RECIFE COLONIAL.pdf` não tem camada de texto (5 blocos de imagem): virou `scanned_image` #ocr
- [k8s] AR-74b: branches `chore/docuparser-core-com-netpol-{hml,prod}` no repo k8s (sem push). Core 8000 e com 8070 recebem só do namespace kube-system (traefik, sem hostNetwork) e do próprio namespace. Falta checar no cluster que nenhum outro namespace chama core/com antes do merge #k8s
- [problema] 14 testes do front em `flows.test.tsx` e `pagination.test.tsx` falham já antes destas mudanças (não acham o texto "Inbox") #frontend

## Relações
- complementa [[AR-89 - retry do OpenRouter no OCR e texto incompleto]]
- relacionado [[Revisão de arquitetura 2026-11]]
