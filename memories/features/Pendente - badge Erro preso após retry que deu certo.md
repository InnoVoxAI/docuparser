---
title: Pendente - badge Erro preso após retry que deu certo
type: note
permalink: docuparser/features/pendente-badge-erro-preso-apos-retry-que-deu-certo
tags:
- pendencia
- process-dashboard
- langextract
- hml
---

# Pendente - badge Erro preso após retry que deu certo

Encontrado em 2026-12-02 (smoke de hml da 0.0.19), documento `img20260526_08221366.pdf`
(tenant_innovox, `e6250371-81d9-4213-a61a-d1c7bdb0b5db`). Ainda não virou AR; o usuário pediu para anotar.

## Sintoma
A Visão Geral mostra o badge "Erro" num documento em `ERP_INTEGRATION_REQUESTED`, que foi validado normalmente.
A extração falhou uma vez (job 54) e a segunda tentativa deu certo (job 55).

## Causa
- `documents/services/process_dashboard.py`: `document_ids_with_error` conta **qualquer** TaskExecution ERROR
  do documento, e `business_status_group` faz `has_error` passar na frente de qualquer status. Uma falha que já
  foi resolvida por nova tentativa deixa o documento "Erro" para sempre. O modal já trata isso desde o AR-91
  ("tentativa anterior"), mas o badge da lista não.

## Correção proposta
- [fix] `document_ids_with_error`: contar só a última TaskExecution de cada etapa (task_name) do documento.
- [fix] langextract: `Connection reset by peer` com o LLM saiu como `retryable: false` →
  `PermanentServiceError` no core. Deveria ser falha que ganha nova tentativa.
- [check] `metadata.extraction` ainda mostra `error` e `job_id: 54` depois que o job 55 deu certo.
  Ver se a tentativa que dá certo deveria limpar isso.
- [resolvido] "ERP: Enviando" desde 2026-12-01 em hml é esperado: `SuperlogicaMode.DISABLED` deixa o documento
  em ERP_INTEGRATION_REQUESTED de propósito (armadilhas do handoff).
- [ref] Roteiro de testes para a equipe de testers (Claude Docs): https://claude.ai/artifact/AjZ28PWr53fjqaBRPkhBxt

## Também visto no mesmo smoke
- [security] hml: o core loga `InsecureKeyLengthWarning`, porque a chave HMAC do JWT tem 22 bytes (o mínimo
  recomendado é 32). Rever o secret.
- [config] hml: o core loga `DEPLOYMENT_ENVIRONMENT = ''`.
- [ops] Para rodar `manage.py` no pod do core, usar `uv run --frozen python manage.py ...`. Com `python` direto,
  dá `No module named 'django'`.

- relates_to [[AR-91]]
