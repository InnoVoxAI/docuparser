---
title: 'Bug conhecido: threads de fundo perdem a conexão quando o Postgres reinicia'
type: note
permalink: docuparser/reference/bug-conhecido-threads-de-fundo-perdem-a-conexao-quando-o-postgres-reinicia
tags:
- bug
- backend-core
- postgres
- background-threads
- incident
---

## Incidente (hml, 24–25/11/2026)

Depois do deploy do Postgres com pgvector no k3s (24/11 19:11), o core parou de
processar documentos, sem nenhum erro no log. O frontend ficou consultando o status
para sempre. As telas continuavam funcionando.

## Causa

- O processamento roda num `ThreadPoolExecutor` em
  `backend-core/documents/services/processing_queue.py`.
- O Django só renova conexões no ciclo de uma requisição HTTP. As threads do pool
  ficavam com a conexão aberta na primeira tarefa e, depois do restart do Postgres,
  toda tarefa falhava em `orchestration_run` → `writer.start` (gravação do run).
- O `Future` devolvido por `_executor.submit` era descartado e a exceção sumia.

## Correção (branch `fix/background-db-connections`)

- `_with_fresh_connection` envolve toda tarefa do pool: `close_old_connections()`
  antes e `connection.close()` no `finally`.
- `_run_document_processing_safely`: `logger.exception("processing_queue_failed …
  last_step=…")` e marca o documento `RECEIVED → OCR_FAILED` com
  `metadata.processing_error`. Não mexe em documento que já avançou.
- `ocr_processor.reset_step()` no início de cada tarefa, para o `last_step` não
  herdar a etapa da tarefa anterior da mesma thread.
- `_run_ocr_safely` (thread nova por chamada) fecha a conexão no `finally`.
- `erp_import/background._run` chama `close_old_connections()` no início.
- Testes: `documents/tests/test_processing_queue.py`.

## Fase 2: varredura (mesma branch)

- `documents/services/processing_recovery.py`:
  - `mark_received_document_failed`, usada também pela fila;
  - `sweep_stuck_processing`, que fecha como FAILED os runs RUNNING mais antigos que
    o limite e marca OCR_FAILED (`error_type=StuckInQueue`) os documentos em
    RECEIVED com `updated_at` mais antigo que o limite e sem run RUNNING recente.
- Comando `manage.py sweep_stuck_documents [--older-than-minutes 30] [--tenant]
  [--dry-run]`. Percorre os tenants ativos e sai com código 1 se algum falhar.
- Por que fechar os runs: `retry_step` (process_dashboard) recusa o retry
  se existe um run RUNNING. Um run órfão bloqueava o retry daquele documento para
  sempre.
- `CONN_HEALTH_CHECKS = True` em `core/settings.py`. Só vale para o ciclo HTTP.
- O probe `/ready` não passou a checar o banco: este bug não seria detectado por
  ele (cada requisição abre uma conexão nova), e o `/diagnostics` já testa o banco.

## AR-26: extração presa (2026-11-27, branch `fix/ar-26-sweeper-extraction`)

- `sweep_stuck_processing` também fecha a extração parada em
  `metadata.extraction.state="running"`, **em qualquer status**. A automática roda em
  OCR_COMPLETED; a manual (`run_langextract_for_document`), em qualquer um.
- Destino: `state="failed"`, `error_type=StuckInQueue`, e o status do documento **não muda**,
  igual a uma falha real (não existe EXTRACTION_FAILED; mover para OCR_FAILED faria o retry
  pagar o OCR de novo). Função: `mark_stuck_extraction_failed`, que confere de novo sob
  `select_for_update` que o doc continua parado.
- Um só limite (`--older-than-minutes`, 30). Toda gravação de `_record_extraction` atualiza
  `Document.updated_at`, então o corte por `updated_at` basta.
- OCR_COMPLETED sem `metadata.extraction` é legítimo (auto-extração desligada): não é tocado.
  ERP_INTEGRATION_REQUESTED também não (SuperlogicaMode.DISABLED, de propósito).
- Runs RUNNING de qualquer etapa já eram fechados (o filtro não olha `name`).
- `SweepResult.stuck_extraction_ids` e `SweepResult.changed`. O comando é idempotente.
- Agendamento: CronJob a cada 10 min (AR-70, repo k8s, ainda não feito). Use
  `args: ["uv","run","--frozen","python","manage.py","sweep_stuck_documents",...]`, porque
  `command: ["python",...]` pula o entrypoint e o python do sistema não tem Django.
  Exemplo em `docuparse-project/docs/TECHNICAL.md`.

## Regra para código novo

Toda thread de fundo que usa o ORM precisa: `close_old_connections()` no início,
`connection.close()` no fim e `try/except` com `logger.exception`. Não depender
do `Future` do executor.

## Pendências (fora do código)

- Depois do restart, documentos que ficaram em RECEIVED não voltam sozinhos para
  a fila: é preciso reprocessar ou reenviar.
- O CronJob da varredura (ver acima) precisa ser criado no repositório de manifests
  do k3s. O YAML de exemplo está em `docuparse-project/docs/TECHNICAL.md`.
- O pipeline por eventos (incluindo o `consume_events`) foi removido. Ver
  [[Remoção do pipeline por eventos e do Camunda]].

Relacionado: [[Bugs pré-existentes na suíte de testes (encontrados na impl. 018)]].

## Atualização 2026-11-27 (AR-24)

As três tarefas do pool em `documents/services/processing_queue.py` (processamento, langextract e despacho do ERP) agora passam por `_with_fresh_connection`. O despacho do ERP era a última que faltava (branch `fix/ar-24-erp-dispatch-fresh-connection`). Relacionado: [[Revisão de arquitetura 2026-11]].


## Atualização 2026-11-28 (AR-34): o pool saiu

`processing_queue.py` (com `_with_fresh_connection`, `_run_document_processing_safely`, `reset_step`) e `test_processing_queue.py` foram removidos. O processamento roda só na fila durável (`jobqueue`, processo `run_worker`), que chama `close_old_connections()` a cada claim, heartbeat e passada do reaper. Um worker morto é recuperado pelo reaper (`jobqueue/reaper.py`, lease 120 s); o sweeper ficou como defesa para o que está fora da fila e ignora documentos e runs com job ativo. A regra "toda thread de fundo com ORM fecha/renova a conexão" continua valendo. Ver [[Fila durável em Postgres - desenho da fase 2 (AR-30..36)]].
