---
title: Smoke da 0.0.17 em hml e AR-68 - logging do com e do langextract
type: note
permalink: docuparser/features/smoke-da-0.0.17-em-hml-e-ar-68-logging-do-com-e-do-langextract
tags:
- architecture-review
- smoke
- logging
- backend-com
- langextract
---

> **Atualização 2026-12-02 (AR-50):** o extrator foi para o backend-ocr, que loga com `logging.basicConfig` em INFO (não lê `DOCUPARSE_LOG_LEVEL`). Os eventos agora são `llm_extractor.<evento>`. Ver [[AR-50..53 - langextract fundido no backend-ocr]].

# Smoke da 0.0.17 em hml e AR-68 - logging do com e do langextract

24ª sessão (2026-11-30). A 0.0.17 foi promovida pelo usuário para hml e prod (`main` = `18ce17b0e`).

## Smoke de hml (o de prod não foi feito)
- [smoke] 6 de 8 passos ok: 422 com 31 páginas (job failed 1/5, OCR_FAILED, sem restart); retry da extração 202 → done em 60 s; duplicado 409 sem crescer o XLEN; drain de 111 s sem thread_dead; job 7 failed 5/5
- [medida] OCR digital 0,4 s; extração 55–60 s; OCR escaneado ~17 s por página; 7 páginas 113 s (pico 708Mi); 23 páginas: pico 961Mi (63% do limit de 1536Mi)
- [achado] O core desiste aos 300 s, e o OCR de escaneado acima de ~17 páginas passa disso: o limite de 30 páginas aceita arquivos que vão falhar (AR-88)
- [achado] 429 do OpenRouter sem retry por página → texto incompleto sem aviso (AR-89); extração done com `auto_extract_skipped_no_schema` (AR-90); UX do modal de retry (AR-91); classificador marca escaneado como digital_pdf (AR-92)

## AR-68 (commit em dev, falta deploy 0.0.18)
- [causa] com e langextract não configuravam logging: o uvicorn só configura os loggers dele, então o INFO da aplicação sumia e o WARNING saía pelo handler de último recurso, sem o `extra`
- [decisão] `configure_service_logging()` em `shared/docuparse_observability`, com nível em `DOCUPARSE_LOG_LEVEL` (o mesmo nome do core), chamado no `api/app.py` do com e do langextract
- [decisão] Aviso com → core com `DOCUPARSE_CORE_SYNC_TIMEOUT_SECONDS` (padrão 15 s, antes 2 s); `core_sync_status=timeout` separado de `failed`; erro no texto do log
- [decisão] O core manda `metadata.tenant_id` (schema) e `metadata.document_id` no `/extract`; `fields_produced` foi para DEBUG (são dados do documento)
- [lição] Em serviço FastAPI sem `basicConfig`, nunca confiar em `extra` nem em logs INFO: confira se o root tem handler

## Relações
- continua [[ARs do smoke da fase 2 (AR-37, AR-38, AR-39, AR-66) - 0.0.17]]
- parte_de [[Revisão de arquitetura 2026-11]]
- relates_to [[Deploy da fase 2 (fila durável) em hml e prod - 0.0.16]]
- [teste] core documents + jobqueue 411 passed (12 min); com 40; langextract 14; shared 81

## AR-60/61 — desenho aprovado em 2026-11-30, implementado na 25ª sessão (ver [[AR-60 e AR-61 - retry do aviso com-core e replay de pendências]])
- [decisão] Retry do aviso com → core só para falhas rápidas (conexão, 502/503/504), 3 tentativas; timeout e 4xx não repetem
- [decisão] Marcador `documents/{slug}/{id}/pending-core-sync.json` no storage com o payload do evento; comando `replay_pending_ingest` no core + CronJob de 10 min
- [bug] `reconcile_storage --delete-orphans` apagaria originais de outros tenants (lista `documents/` inteiro e confere só o schema atual); a correção entra no AR-61
- [preferência] Smoke de prod só quando AR-68, 60, 61, 63 e 64 estiverem prontas, junto com o deploy da 0.0.18; uma sessão por AR para não acumular contexto
- detalhado_em: docs/architecture-review-2026-11/tasks.md (abaixo do AR-61)
