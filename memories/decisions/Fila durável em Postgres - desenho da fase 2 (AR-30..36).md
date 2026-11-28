---
title: Fila durável em Postgres - desenho da fase 2 (AR-30..36)
type: note
permalink: docuparser/decisions/fila-duravel-em-postgres-desenho-da-fase-2-ar-30..36
tags:
- arquitetura
- fila
- fase-2
- decisao
---

Detalhamento em `docs/architecture-review-2026-11/tasks.md` (fase 2, em `dev` desde o #85), 2026-11-27. AR-30 implementado (ver abaixo).

## Decisões do usuário
- [decisao] Tabela nova `ProcessingJob` num app novo `jobqueue` em SHARED_APPS (schema public), com `tenant_schema` e `document_id` sem FK. `OrchestrationRun`/`TaskExecution` continuam como auditoria e dashboard; o job guarda o `run_id`.
- [decisao] Tabela própria com `SELECT … FOR UPDATE SKIP LOCKED`, sem lib (procrastinate exige psycopg3, e o core usa psycopg2; nenhuma lib conhece django-tenants).
- [decisao] Fila global, não por tenant. Idempotência pela constraint única parcial (tenant_schema, document_id, step) com status em queued/running.
- [decisao] Retry transitório: 5 tentativas reagendadas por `run_after` (30 s, 2 min, 8 min, 30 min, ±20% de jitter). Permanente vai direto para failed. Heartbeat perdido conta como tentativa. `erp_dispatch` tem max_attempts=1 e nunca volta para a fila sozinho (heartbeat perdido → ERP_FAILED).
- [decisao] Troca: comando idempotente `enqueue_pending_documents`, que roda uma vez no deploy.
- [decisao] O retry de etapa e o reprocess de OCR enfileiram (202/409). O OCR manual e o langextract manual seguem síncronos.
- [decisao] Duplicado por sha256 com `pg_advisory_xact_lock`, sem índice único (prod pode ter duplicados, e seria migration em tabela existente).

## Achados (dev @ 904ab330)
- [bug] O `@task` nunca levanta exceção: uma falha de OCR ou extração deixa o documento em RECEIVED com o run FAILED. O AR-33 corrige.
- [bug] O duplicado é detectado por `original_filename`, check-then-insert, sem trava.
- [fato] `submit_document_langextract` é código morto. `retry_step` confere o run RUNNING sem trava.

## AR-30 implementado (2026-11-27, `feat/ar-30-processingjob`)
- [fato] App `backend-core/jobqueue` em SHARED_APPS: `models.py` (`ProcessingJob`), `policy.py` (`StepPolicy`, `STEP_POLICIES`, `policy_for`) e `migrations/0001_initial.py`, gerada por makemigrations e sem dependências. Nenhuma migration existente mudou. **Não rodada em hml**: sobe com a tag da fase 2.
- [decisao] Choices em minúsculas (`queued`/`running`/`done`/`failed`/`cancelled`; `ocr`/`extraction`/`erp_dispatch`), porque o worker usa SQL cru. O `OrchestrationRun` usa maiúsculas.
- [decisao] Nomes que o AR-31 e o AR-32 usam: unique parcial `jobqueue_one_active_job_per_step` (alvo do ON CONFLICT), índice de claim `jobqueue_claim_idx` `(run_after, id) WHERE status='queued'` e índice de recuperação **parcial** `jobqueue_recovery_idx` `(heartbeat_at) WHERE status='running'`.
- [decisao] CheckConstraints no banco: `jobqueue_valid_step`, `jobqueue_valid_status` e `jobqueue_attempts_within_max`. Ou seja, o claim (`attempts+1`) nunca pode passar de `max_attempts`.
- [decisao] `max_attempts` sem default: o enqueue copia de `policy_for(step)`.
- [bug] O `pytest.ini` do core só coleta classes `Test*`. Cinco classes `tenant_db` simples nunca rodaram (TenantIsolationTests, TenantSchemaIsolationTests, NewTenantGlobalCatalogRegressionTests, CatalogGlobalityTests, CheckCatalogDivergenceTenantTests). Não corrigido.
- [fato] Testes: `jobqueue/tests/test_models.py`, 15 passed contra Postgres (inclui a tabela ausente no schema de um tenant real).

## AR-32 implementado (2026-11-27, `feat/ar-32-run-worker`)
- [fato] `manage.py run_worker [--concurrency 2] [--poll-interval 2] [--steps …]` e `entrypoint.sh worker`. Arquivos: `jobqueue/{worker,dispatch,backoff,services}.py`. Nada enfileira em produção até o AR-31.
- [decisao] O `enqueue` (`jobqueue/services.py`, devolve `(job, created)`, aceita `tenant_schema` e `orchestration_run_id`) nasceu no AR-32 para o encadeamento ocr → extraction, feito na mesma transação do `done`. O AR-31 só o liga às rotas.
- [decisao] Contrato `@task` ↔ worker: `TaskError.retryable` (True se a exceção está em `retry_on`); tasks da fila `ocr_job_task`/`extraction_job_task` com `max_attempts=1`; `current_attempt_override` faz o `TaskExecution.attempt` gravar a tentativa do job.
- [decisao] Cada job fecha o run `document_processing` e o próximo o reabre (`orchestration_run(resume=True)`, `DjangoOrchestrationRunWriter.resume`). Run aberto durante o backoff seria fechado pelo sweeper.
- [decisao] `erp_dispatch` sem run nem `@task`, como o pool. Erro fora do `@task` = transitório; tenant inexistente = permanente (`TenantNotFound`). Liveness `/tmp/worker-alive` depende só das threads vivas.
- [bug] O Django desliga a decodificação de jsonb do psycopg2: num cursor cru, o `payload` chega como texto. O worker faz `json.loads`.
- [fato] O `now()` do Postgres numa transação (e em `TestCase`) é o horário do BEGIN: o claim compara `run_after` com o relógio do Python, o mesmo do enqueue.
- [fato] `uv run` repassa sinais ao python: um SIGTERM ao grupo chega duas vezes. Um segundo sinal só força a saída se vier mais de 2 s depois do primeiro.
- [fato] `close_old_connections()` dentro de um `TestCase` fecha a conexão do teste (autocommit desligado). Por isso o loop fica separado de `claim_next`/`run_job`/`heartbeat_tick`.
- [fato] Testes: `jobqueue/tests/test_worker.py` 42 passed (jobqueue 57), shared 81. Intermitente sem relação: `test_process_dashboard_api::test_ordering_by_filename_status_and_last_update`.

## AR-31 implementado (2026-11-28, commit direto em `dev`)
- [fato] Flag `DOCUPARSE_PROCESSING_MODE` (`thread` padrão | `queue`) em `core/settings.py` via `core/env.py:env_choice` (valor inválido → ImproperlyConfigured). As rotas consultam `jobqueue.services.queue_mode()` a cada chamada (vale `override_settings`). hml e prod seguem em `thread` até o AR-34/35.
- [decisao] document-received: `consume_document_received` + `enqueue(ocr)` no mesmo `atomic` da view (o atomic do consume vira savepoint). ERP: `transition_to` + `enqueue(erp_dispatch, payload=evento)` num `atomic` em `publish_erp_integration_requested`; com `DISABLED` não enfileira.
- [decisao] Retry de etapa e reprocess: 202 `{job_id, status, step, document_id}`; 409 `{detail, job_id}` se houver **qualquer** job ativo de ocr/extraction do documento (`services.active_job`), não só da mesma etapa. Função nova `process_dashboard.enqueue_retry_step`; o `retry_step` síncrono fica para o modo thread.
- [decisao] Nome do run em `payload["run_name"]` (`retry_<step>`), lido em `dispatch.run_name_for` e herdado pela extração encadeada. O `retry_ocr` em fila **encadeia a extração** no mesmo run (em thread, só roda o OCR).
- [decisao] Reprocess: run `document_processing`, `payload={"force": true}` (só passa a valer no AR-33) e `REJECTED → RECEIVED` no mesmo atomic (desfeito no 409).
- [fato] Frontend sem mudança: o reprocess (`useDocumentMutations.ts`) ignora o corpo e recarrega a lista; o retry de etapa não tem chamador no front.
- [fato] Testes: `jobqueue/tests/test_enqueue.py` (rollback forçado, evento repetido, 409, 202), run_name em `test_worker.py`, `QueueModeTests` em `test_erp_flow.py` (o worker envia ao ERP), retry em fila de ponta a ponta em `test_process_dashboard_api.py`, `core/tests/test_env.py`.

## AR-33 implementado (2026-11-28, commit direto em `dev`)
- [decisao] Pré-checagem `jobqueue/dispatch.py:precheck` antes do `@task` e fora do run: `ocr` com `raw_text_uri` e objeto no storage (um HEAD no S3; erro = ausente) não chama o backend-ocr, só leva RECEIVED/OCR_FAILED a OCR_COMPLETED; `extraction` com `metadata.extraction.state=="completed"` termina `done`. `payload["force"]` (`services.FORCE_KEY`) desliga as duas.
- [decisao] O retry de etapa em fila manda `force` implícito, e o `ocr` forçado repassa o `force` à extração encadeada. Sem isso, o reprocess deixaria a extração antiga sobre o texto novo.
- [decisao] Status permitidos: `ocr` em RECEIVED, OCR_FAILED, OCR_COMPLETED, VALIDATION_PENDING; `extraction` em OCR_COMPLETED, VALIDATION_PENDING (`ocr_processor.*_JOB_EXPECTED_FROM`). Fora disso, ou se mudar durante a chamada paga, o job vira `cancelled` (`DocumentStatusChanged`), sem gravar. Trava em `Document.lock_expecting` / `transition_locked`. Só a fila trava; thread e endpoints síncronos não mudam.
- [decisao] O efeito da falha definitiva fica em `jobqueue/effects.py:apply_failure_effect`, no `_finalize`, na mesma transação do `failed` e só com a guarda `locked_by` ok. `ocr` → OCR_FAILED (de RECEIVED/OCR_FAILED) + `metadata.processing_error` com job_id/attempts; `extraction` → state failed; `erp_dispatch` → `apply_outcome("erp.failed")` retentável/outcome_unknown, só em ERP_INTEGRATION_REQUESTED. O reaper do AR-34 deve reusar essa função.
- [decisao] Modo thread **não** ganhou o efeito (some no AR-34; o sweeper cobre).
- [decisao] Duplicado por sha256 (`event_consumers._reject_duplicate`): `pg_advisory_xact_lock(hashtext(schema||':'||sha256))` + exists, em qualquer status (inclusive REJECTED). Sem sha256, vale o nome. Validado pelo usuário: o mesmo arquivo com outro nome é duplicado, e o mesmo nome com conteúdo diferente não é.
- [fato] O contrato `DocumentReceivedEvent` aceita sha256 `None`, mas não `""` (min_length=64).
- [fato] O primeiro `TransactionTestCase` com tenant real está em `documents/tests/test_duplicate_sha256.py` (`delete(force_drop=True)` no tearDown).
- [bug] Num side effect de mock dentro de um job, `_in_tenant` volta o schema para o `public` no meio do job ("relation documents_document does not exist"). Atualize direto, porque o tenant já está setado.
- [fato] Testes: `jobqueue/tests/test_idempotency.py` 22, `test_duplicate_sha256.py` 7.

## AR-34 implementado (2026-11-28, commit direto em `dev`)
- [decisao] Reaper em `jobqueue/reaper.py:reap_expired`, numa thread própria do worker (`DOCUPARSE_JOB_REAPER_INTERVAL`, 30 s). Lease único `DOCUPARSE_JOB_LEASE_SECONDS` (120) para todas as etapas: o heartbeat roda em thread separada, então o OCR de 300 s continua batendo.
- [decisao] Um job por transação, `FOR UPDATE SKIP LOCKED`, comparando com `clock_timestamp()`. Sobra tentativa → `queued` com backoff (`HeartbeatLost`); esgotado → `failed` + `apply_failure_effect` com o tenant setado; `erp_dispatch` sempre `failed` (ERP_FAILED). O run RUNNING do job é fechado como FAILED. Erro no efeito desfaz só aquele job.
- [decisao] Backfill `enqueue_pending_documents [--tenant] [--dry-run] [--run-older-than-minutes 10]` (`jobqueue/backfill.py`), à mão depois do rollout, não no initContainer `release` (os pods antigos ainda processando pagariam o OCR duas vezes). Extração `failed` não volta sozinha. Sem `force`.
- [decisao] Saíram `processing_queue.py`, `DOCUPARSE_PROCESSING_MODE`, `queue_mode`, `env_choice`, o `retry_step` síncrono, `ocr_task`/`extraction_task` e o endpoint `process-ocr` (sem chamador). O langextract manual continua síncrono. `GUNICORN_WORKERS` padrão 2. Compose ganhou `backend-core-worker`.
- [decisao] O sweeper ignora documentos com job ativo (inclusive em backoff) e runs de job ativo; loga `jobqueue_oldest_queued | minutes | count` (só log, o core não tem métricas OTel).
- [fato] Mudança visível: falha definitiva de OCR → OCR_FAILED na hora (sai de "pending" no dashboard). O span `jobqueue.<step>` não tem mais Link com a requisição.
- [bug] Risco aceito: banco fora por mais que o lease devolve job vivo à fila; a chamada paga pode repetir e o `run_step` antigo pode gravar o documento antes da guarda `locked_by`.
- [fato] Testes: `jobqueue/tests/test_reaper.py` 13 (TransactionTestCase com tenant real), `test_backfill.py` 12, `test_processing_recovery.py` 29. Os testes de modo thread migraram para fila (helpers que drenam com `claim_next`/`run_job`).

## Plano
Ordem: AR-30 → (AR-31 ∥ AR-32) → AR-33 → AR-34 → AR-35; AR-36 no fim. Flag `DOCUPARSE_PROCESSING_MODE=thread|queue` até o AR-34, que remove o pool, libera gunicorn com mais de 1 worker e muda o CronJob do sweeper para 30 min / `--older-than-minutes 60`. O AR-35 cria `docuparser-core-worker` (args worker, liveness por exec em `/tmp/worker-alive`, grace de 360 s, resources iguais ao web do AR-05) em `docuparser-core/`, para pegar o sed da tag.

- relates_to [[Revisão de arquitetura 2026-11]]
- relates_to [[Retry classificado no orquestrador (AR-27)]]
- relates_to [[Bug conhecido: threads de fundo perdem a conexão quando o Postgres reinicia]]

## AR-35 implementado (2026-11-28, repo k8s sem push; docs em `dev`)
- [fato] Repo `innovox-kubernetes-deployments`: `chore/docuparser-core-worker` @ 7c579fe, **empilhada em `chore/docuparser-probes-resources`**, com `apps/docuparser/{hml,prod}/docuparser-core/worker-deployment.yaml` e `GUNICORN_WORKERS: "2"` no `env:` do container web. O commit fd62e76 em `chore/docuparser-sweep-cronjob` passou o CronJob para `*/30` com `--older-than-minutes 60`.
- [decisao] Worker: 1 réplica, `strategy: Recreate`, label `app: docuparser-core-worker` (fora do Service do web), `args: ["worker"]`, `terminationGracePeriodSeconds: 360` (o grace é 330 s), startup 10 s × 18 e liveness 30 s × 3 por exec `sh -c 'test $(( $(date +%s) - $(stat -c %Y /tmp/worker-alive) )) -lt 90'`, sem readiness, resources do web (100m/384Mi, limite de 1Gi). Lease e reaper nos padrões (120/30).
- [decisao] O backfill `enqueue_pending_documents` roda por `kubectl exec deploy/docuparser-core-worker -- uv run --frozen python manage.py enqueue_pending_documents --dry-run` (depois sem `--dry-run`), após o rollout. Não há Job: na pasta sincronizada pelo ArgoCD ele seria imutável, e o sed da tag quebraria o sync.
- [decisao] `GUNICORN_WORKERS` fica no `env:` do web e não na `docuparser-config`, que o worker, o CronJob e o release também leem (e três branches mexem nela).
- [bug] O worker precisa da ConfigMap `docuparser-events-config` (AR-10), porque o `erp_dispatch` publica eventos. Sem ela mergeada antes, o pod fica em `CreateContainerConfigError`.
- [fato] Merge simulado das 7 branches k8s (debug-off, core-release, events-config, worker-flags-off, probes-resources, sweep-cronjob, core-worker) sem conflito, com 38 documentos YAML válidos e 8 linhas `image: ...docuparser-core:` para trocar no deploy final. Com a tag do AR-34, o web só enfileira: o worker sobe no mesmo sync.
- relates_to [[AR-05 e AR-70 - probes, resources e CronJob do sweeper]]

## AR-36 implementado (2026-11-28, commit direto em `dev`)
- [fato] `jobqueue/tests/test_durable_pipeline.py`: 9 testes, ~35 s, `TransactionTestCase` com tenants reais. Mock só nas fronteiras: `requests.request` (ponto único de `service_errors.request_json`) para backend-ocr e langextract, sessões falsas do Superlógica (SANDBOX, conector real) e storage local em tmpdir. Cenários: restart com reaper, evento duplo e arquivo duplicado, 400 vs 503 com relógio congelado (`timezone.now` falso, sem freezegun), `erp_dispatch` sem reenvio, isolamento com o mesmo UUID em dois tenants, retry manual depois de `failed`.
- [decisao] Worker "morto" = `run_job` numa thread, sem heartbeat, com `locked_by` de outro host e preso na chamada externa; worker B = `Worker` real com `lease_seconds=1`, `reaper_interval=0.2` e rng zero.
- [bug] Corrigido: o worker que perdeu o lease regravava o `OrchestrationRun` COMPLETED do outro worker como FAILED. `ClaimedJob.locked_by` (preenchido no claim) + `dispatch._OwnedRunWriter` (fecha o run só se o job segue `running` com esse `locked_by`, `FOR SHARE`). Log `jobqueue_run_close_skipped_lock_lost`.
- [bug] Corrigido: o mesmo evento document-received em paralelo dava 500 (`IntegrityError` em `DocumentEvent.event_id`). `_record_event_once` grava num savepoint e relê ao perder a corrida.
- [fato] Armadilhas: `SchemaConfig` é global (semear com `get_or_create`); o heartbeat do `Worker` renova jobs com `locked_by` que começa com `hostname:pid`.
- [fato] Suítes: jobqueue + documents 403 passed; orchestrator + erp_export 98 passed. Fase 2 completa no código; falta o deploy final em hml.
