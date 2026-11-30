---
title: AR-90 e AR-91 - extração pulada e job ativo no pipeline
type: note
permalink: docuparser/features/ar-90-e-ar-91-extracao-pulada-e-job-ativo-no-pipeline
tags:
- architecture-review
- dashboard
- jobqueue
- frontend
---

# AR-90 e AR-91: extração pulada e job ativo no pipeline

Feito na 29ª sessão (2026-11-30), em `dev`, commit `e41fe1f3b` em `dev`, sem deploy.

## Observações
- [decision] AR-90 sem migration (escolha do usuário): o job de extração continua `done`, mas grava `payload.outcome` (`skipped_no_schema`, `skipped_no_text`, `skipped_unreadable_text`, `skipped_disabled`). Não foi criado um status `skipped` no ProcessingJob. #ar-90
- [fact] O fluxo do outcome: `auto_extract_after_ocr` devolve `EXTRACTION_SKIPPED_*` → payload do TaskExecution (`_extraction_task_body`) → `StepResult.outcome` (dispatch) → `Outcome.outcome` → `_finalize` do `done` faz `payload || {'outcome': ...}`. #ar-90
- [fact] Em `build_pipeline_detail`, uma extração `OK` com `outcome` `skipped*` vira status de etapa `SKIPPED`. No front, a caixa Ingestão fica âmbar ("Sem extração"), é clicável e permite "Tentar extração de novo". #ar-90
- [fact] AR-91: o pipeline expõe `active_job` (ProcessingJob queued/running) em `ocr` e `extraction`. Com job ativo, a Ingestão fica "Em andamento", o poll continua e o modal mostra uma faixa, marca os erros antigos como "tentativa anterior" e esconde o retry. O cabeçalho mostra o nome e o id do documento. #ar-91
- [fact] A linha de log do modal foi para `frontend/src/modules/processes/components/IngestionLogEntry.tsx`. #ar-91

## Relações
- part_of [[Revisão de arquitetura 2026-11]]
