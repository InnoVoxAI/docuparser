---
title: ARs do smoke da fase 2 (AR-37, AR-38, AR-39, AR-66) - 0.0.17
type: note
permalink: docuparser/features/ars-do-smoke-da-fase-2-ar-37-ar-38-ar-39-ar-66-0.0.17
tags:
- architecture-review
- ocr
- jobqueue
- langextract
- backend-com
- frontend
---

# ARs do smoke da fase 2 (AR-37, AR-38, AR-39, AR-66) - 0.0.17

Feitos na 23ª sessão (2026-11-28), commitados direto em `dev`, versão 0.0.17 (`4772bbe04`).
**Ainda sem deploy**: falta push de `dev` e a promoção para `staging`/`main`. Achados do smoke
da [[Deploy da fase 2 (fila durável) em hml e prod - 0.0.16]].

## Observações
- [ocr] AR-37 (`6b71f0b93`): o openrouter (300 DPI) e o tesseract (160 DPI) renderizavam todas as páginas numa lista; 170 páginas ≈ 4 GB → OOMKilled (limit 1536Mi). Agora `backend-ocr/infrastructure/pdf_pages.py:iter_pdf_page_images` gera uma página por vez #memoria
- [ocr] Acima de `OCR_MAX_SCANNED_PAGES` (padrão 30; **15 desde o AR-88**, ver [[AR-88 e AR-94 - limite de páginas do OCR e com falha fechado]]), `ScannedPdfTooLargeError` sobe sem fallback e a rota `/api/v1/process` responde 422; o core trata como permanente e o documento vai para OCR_FAILED na 1ª tentativa #limite
- [ocr] O OOM no meio da requisição chega ao core como ConnectionError (transitório): era isso que fazia o job virar poison pill
- [jobqueue] AR-38 (`e59c580f2`): durante a parada, `_write_alive_file` grava sem olhar as threads; log novo `jobqueue_job_started` no `run_job`
- [extraction] AR-39 (`e4cdb6410`): o langextract **não** é serial (usa `run_in_threadpool`); o `OPENROUTER_TIMEOUT` do urllib vale por leitura, não no total, então a chamada ao LLM pode passar de 120 s. Core: `DOCUPARSE_EXTRACTION_TIMEOUT_SECONDS` (padrão 300)
- [frontend] Botão "Tentar extração de novo" no `IngestionLogsModal` (componente `RetryExtractionButton`, `operations.access`, `POST /documents/<id>/retry/extraction`); `describeStepError` em `shared/utils/errorMessages.ts` traduz o erro, e o texto cru fica em "Detalhes técnicos"
- [backend-com] AR-66 (`cedc8d883`): `ingest_document` chama o core antes de publicar `document.received`; num 409 não publica e apaga o original
- [backend-com] Não há consumidor do stream `document.received` no código; o com espera só 2 s pelo core (AR-68)
- [tests] O hook `frontend-prettier` roda `prettier --write .` no front inteiro, e o pre-commit guarda as mudanças fora do commit antes de rodar; arquivos fora do padrão no HEAD fazem o hook falhar. O usuário aceita qualquer mudança do prettier

## Relações
- relates_to [[Deploy da fase 2 (fila durável) em hml e prod - 0.0.16]]
- relates_to [[Revisão de arquitetura 2026-11]]
- relates_to [[Preferências de trabalho do usuário]]
- relates_to [[Fila durável em Postgres - desenho da fase 2 (AR-30..36)]]
