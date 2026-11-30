---
title: AR-60 e AR-61 - retry do aviso com-core e replay de pendências
type: note
permalink: docuparser/features/ar-60-e-ar-61-retry-do-aviso-com-core-e-replay-de-pendencias
tags:
- architecture-review
- backend-com
- backend-core
- k8s
---

Implementado na 25ª sessão (2026-11-30), commits direto em `dev`, **sem deploy** (vai na 0.0.18, depois do AR-63 e do AR-64). Desenho aprovado pelo usuário na 24ª sessão (tasks.md, abaixo do AR-61).

## Observations
- [feature] com: até 3 tentativas do aviso ao core (esperas de 0,5 s e 1,5 s) só para conexão recusada/resetada, DNS e HTTP 502/503/504; timeout e 4xx não repetem; logs com `attempt=N/3` #ar-60
- [feature] com: `timeout`/`failed` na última tentativa grava `documents/{slug}/{id}/pending-core-sync.json` (evento, tenant_slug, skip_auto_process, status, erro, tentativas, created_at); se a gravação falhar, sai um ERROR `document_pending_core_sync_marker_failed` e o upload responde como antes #ar-60
- [feature] core: o corpo da view document-received virou `ingest_document_received` em `documents/services/document_received.py`, usado pela view e pelo replay #ar-61
- [feature] core: comando `replay_pending_ingest [--older-than-minutes 5] [--tenant] [--dry-run]`. Document existe → apaga o marcador; não existe → ingest + apaga; duplicado → apaga original e marcador; marcador ilegível fica no storage e o comando sai com 1 #ar-61
- [bug] `reconcile_storage` storage-to-db agora só olha `documents/{slug do tenant atual}/` e recusa rodar fora de um tenant; objeto com marcador nunca é órfão. Antes, o `--delete-orphans` apagaria os originais de outros tenants #ar-61
- [deploy] CronJob `docuparser-core-replay-pending` `*/10` em hml e prod, commit f2f6110 na branch `chore/docuparser-replay-pending` do repo k8s, sem push; mergear só depois do build da 0.0.18
- [gotcha] O `sleep` do retry fica em `document_ingest._sleep`; o conftest do com troca por um no-op, então os testes não esperam de verdade
- [gotcha] O teste do jobqueue que força rollback passou a fazer patch em `documents.services.document_received.enqueue` (antes `documents.views.enqueue`)

## Relations
- continua [[Smoke da 0.0.17 em hml e AR-68 - logging do com e do langextract]]
- parte_de [[Revisão de arquitetura 2026-11]]
- relacionado [[AR-05 e AR-70 - probes, resources e CronJob do sweeper]]
