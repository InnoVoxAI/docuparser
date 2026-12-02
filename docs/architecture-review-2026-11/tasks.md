# Backlog acionável

Formato: **ID · título**. Cada tarefa traz finding de origem, arquivos, critério de aceite e
dependências. As linhas citadas são de 2026-11-26 e precisam ser conferidas.
Estado de cada tarefa: [work_in_progress.md](work_in_progress.md).
⚠️ = toca prod, credenciais ou migrations: **confirmar com o usuário antes**.

---

## Fase 0 — Segurança e produção imediata

### AR-01 · Fechar `POST /api/ocr/process`
- **Origem:** A1. **Arquivos:** `backend-core/documents/views.py:183+`, `documents/urls.py:50`.
- **Fazer:** verificar se algum cliente usa a rota (frontend: `grep -rn "ocr/process\b"`;
  testes; backend-com). Se ninguém usar, remover. Se alguém usar, converter para view DRF
  com autenticação e permissão.
- **Aceite:** sem JWT ou token, a rota retorna 401 ou 404. Há um teste cobrindo isso.

### AR-02 · Token interno falhando fechado
- **Origem:** A2. **Arquivos:** `backend-core/documents/views.py:133-156`, `core/settings.py`.
- **Fazer:** fora de `DEBUG` (ou com `DOCUPARSE_ENV in {hml,prod}`), a ausência do token
  impede o boot ou devolve 503. Remover `teste456` da mensagem.
- **Aceite:** existem testes para token ausente em prod e em dev. A mensagem fica limpa.

### AR-03 · `DEBUG=False` em prod ⚠️
- **Origem:** D2. **Arquivo:** `innovox-kubernetes-deployments/apps/docuparser/prod/config-map.yaml:7`
  (repo separado).
- **Fazer:** antes, conferir se algo depende de DEBUG=True (servir estáticos ou media pelo
  Django, `ALLOWED_HOSTS`, mensagens de erro usadas pelo front).
- **Aceite:** prod sobe com DEBUG=False e o smoke test de login, upload e validação passa.

### AR-04 · Servidor de produção no backend-core ⚠️
- **Origem:** D1. **Arquivos:** `backend-core/Dockerfile` (CMD), `backend-core/entrypoint.sh`,
  `backend-core/pyproject.toml`, deployments k8s.
- **Fazer:** adicionar o gunicorn e trocar `runserver` por
  `gunicorn core.wsgi -w N --timeout 120`. **Atenção ao pool de threads em processo:**
  com N workers do gunicorn, há N pools (até a fase 2). Usar `-w 1 --threads 4`, ou
  `--preload` desligado, para não multiplicar processamento enquanto a fila durável não
  existe. Tirar `migrate_schemas` e `seed_data` do caminho de boot e passá-los para um
  initContainer ou Job. O CMD atual do Dockerfile roda `migrate` (só public), divergindo
  do `entrypoint.sh`: unificar.
- **Aceite:** o container sobe com gunicorn em compose e hml. As migrations rodam uma vez
  por deploy.

### AR-05 · Probes e resources no k8s ⚠️
- **Origem:** D3, D9. **Arquivos:** `innovox-kubernetes-deployments/apps/docuparser/{hml,prod}/docuparser-*/deployment.yaml`.
- **Fazer:** descomentar liveness (`/health`) e readiness (`/ready`). Definir requests e
  limits (o backend-ocr precisa de mais memória). Ver também AR-72 (`/ready` real).
- **Aceite:** os pods passam a ficar Ready via probe em hml antes de ir para prod.
- **Feito (2026-11-27, falta deploy):** k8s em `chore/docuparser-probes-resources` (empilhada no
  `core-release`); código em `fix/ar-05-blocking-routes` (rotas de trabalho de ocr, langextract e com
  no threadpool, senão o `/health` trava durante o OCR). Endpoints reais do core:
  `/api/ocr/health` e `/api/ocr/ready`. Detalhes em `work_in_progress.md`.

### AR-06 · Segredos versionados no repo de deploy ⚠️ (usuário)
- **Origem:** A6, D-06. Agentes **não** editam segredos (guardrail do CLAUDE.md). Apenas
  lembrar o usuário.

### AR-07 · Destino do `/admin/` do Django ⚠️
- **Origem:** levantamento do AR-03 (2026-11-27). **Arquivos:** `backend-core/core/urls.py`,
  `core/settings.py`, `backend-core/Dockerfile`.
- **Contexto:** `/admin/` está exposto em prod (`docuparser-core.innovox.ai/admin/login/`
  responde 200). O CSS só aparece porque a 0.0.15 roda `runserver` com `DEBUG=True`. Não há
  `STATIC_ROOT` nem whitenoise, então sob gunicorn (AR-04) o admin fica sem estilo, com DEBUG
  ligado ou não. Nenhum app registra modelo no admin (só os padrões de `auth` e
  `token_blacklist`), e nada no front ou na documentação aponta para ele. Provavelmente o
  login também falha: o Traefik termina o TLS e não há `SECURE_PROXY_SSL_HEADER` nem
  `CSRF_TRUSTED_ORIGINS` (não testado com POST).
- **Fazer:** decidir com o usuário. (a) Tirar a rota `/admin/` (recomendado se ninguém usa),
  ou (b) mantê-la: whitenoise, `STATIC_ROOT`, `collectstatic` no Dockerfile,
  `SECURE_PROXY_SSL_HEADER` e `CSRF_TRUSTED_ORIGINS`.
- **Aceite:** em (a), `/admin/` responde 404. Em (b), login no admin de hml funciona e com CSS.
- **Decisão (2026-11-27):** opção (a).

---

## Fase 1 — Limpeza e rede de segurança

### AR-10 · Tirar Redis e barramento de onde não é usado
- **Origem:** L1, L4. **Arquivos:** `docker-compose.yml:177,278,323` (core, ocr,
  langextract), `backend-ocr/pyproject.toml`, `langextract-service/pyproject.toml`, setup do
  `RedisInstrumentor` nesses serviços.
- **Fazer:** remover `DOCUPARSE_EVENT_BUS`, `REDIS_URL` e o `depends_on: redis` de ocr e
  langextract. O core e o com publicam: manter até D-04, mas adicionar `MAXLEN ~` no `xadd`
  (`shared/docuparse_events/__init__.py:95`) para as streams pararem de crescer.
- **Aceite:** o compose sobe sem Redis para ocr e langextract, e os testes passam.

### AR-11 · Remover as flags de worker do ConfigMap ⚠️
- **Origem:** L5. `prod/config-map.yaml:14-18` (e hml). Confirmar que a imagem em prod já
  não tem workers (a tag k8s está em 0.0.14; a remoção entrou depois?).

### AR-12 · Contratos e scripts mortos
- **Origem:** L2, L3. Remover `OCRCompletedEvent`, `OCRFailedEvent`, `LayoutClassifiedEvent`,
  `ExtractionCompletedEvent` (com os exemplos JSON e os testes correspondentes),
  `shared/consume_fake_event.py`, `shared/publish_fake_event.py` e `consume`/`consume_entries`
  se nada mais os chamar (`grep` antes).

### AR-13 · Renomear os pyprojects `atoms`
- **Origem:** L4. `backend-ocr/pyproject.toml`, `langextract-service/pyproject.toml`: nome e
  descrição corretos. Regenerar o `uv.lock` de cada um.

### AR-14 · Diretórios e arquivos sem uso
- **Origem:** L6, L7, L8, X4. Apagar do disco `camunda-workers/` e `layout-service/` (só
  `.pyc`, não versionados). Perguntar ao usuário sobre `backend-core/not-used-with-s3/`.
  Remover o volume `docuparse-events` se D-04 = a. Limpar as dependências do
  `pyproject.toml` da raiz. Perguntar sobre `/docuparser/scripts/docker-compose.yml` (OLMOCR).
  Perguntar se `tests/load/simulate_module_load.py` é consertado ou apagado: já estava
  quebrado em `dev` (importa `backend_com` de `backend-com/src`; visto no AR-12).

### AR-15 · Reescrever `docs/architecture.md`
- **Origem:** X1. Usar [findings.md §1](findings.md) e, depois das decisões, o diagrama-alvo.
  Incluir: serviços, portas reais, fluxo do documento, multi-tenancy, storage e
  observabilidade.

### AR-16 · Docs desatualizados
- **Origem:** X2, X3, L10. `docuparse-project/README.md`, `docs/TECHNICAL.md`,
  `.env.example:73-76`, `docs/langextract_integration_map.md`, `docs/fixplans/*` (marcar como
  histórico ou apagar), o texto sobre Zeebe em `tracing.py:135`, o comentário de DLQ em
  `frontend/vitest.config.ts:32` e o item de Operações em `frontend/TYPESCRIPT_MIGRATION.md:421`.

### AR-17 · Tabela única de env vars
- **Origem:** D10. `docs/configuration.md`, com cada variável por serviço, default, onde é
  definida (compose, ConfigMap, Secret) e se é obrigatória em prod.

### AR-20 · CI de backend
- **Origem:** D4. Novo workflow (ou job no `ci.yaml`) com matriz por serviço: `uv sync`,
  `ruff check`, `pytest`. Para o core: Postgres como service container e
  `python manage.py makemigrations --check --dry-run`. Usar `run_script.sh` como referência
  das env vars.
- **Aceite:** um PR que quebre um teste de backend falha no CI.

### AR-21 · O build de imagem depende dos testes
- O build e o deploy só rodam depois do AR-20 verde.

### AR-22 · Tags imutáveis
- **Origem:** D5. Tag = `<versão>-<sha curto>`. O deploy grava essa tag no repo k8s. Nunca
  republicar a mesma tag.

### AR-23 · Corrigir `ci.yaml:18`
- **Origem:** L9. Referência a `steps.check_version.outputs.SKIP`, que não existe.

### AR-24 · Conexões nas threads restantes
- **Origem:** P6. `processing_queue.py`: envolver `_run_erp_dispatch` e
  `_run_langextract_safely` com `_with_fresh_connection`. Escrever um teste no padrão de
  `documents/tests/test_processing_queue.py`.

### AR-25 · Remover `start_document_ocr_thread`
- **Origem:** P7. `ocr_processor.py:447-457`, sem chamadores (confirmar com grep).

### AR-26 · Ampliar o sweeper e agendá-lo (paliativo até a fase 2)
- **Origem:** P2. `processing_recovery.py`: cobrir extração presa (OCR_COMPLETED +
  `metadata.extraction.state="running"`) e runs RUNNING órfãos de qualquer etapa. Agendar
  via CronJob (ver AR-70).
- **Feito (código):** extração presa em qualquer status vira `state="failed"`
  (`StuckInQueue`), com status inalterado; um só limite (30 min); comando idempotente. Falta o
  CronJob (AR-70, repo k8s); o manifesto de exemplo está em `docuparse-project/docs/TECHNICAL.md`.

### AR-27 · Retry classificado no orquestrador
- **Origem:** P3. `shared/docuparse_orchestrator/decorators.py`: aceitar `retry_on`
  (exceções transitórias: timeout, conexão, HTTP 429 e 5xx). Erros permanentes não fazem
  retry. Nos clientes (`ocr_client.py`, `langextract_client.py`), levantar exceções tipadas.
- **Aceite:** um teste mostra que um 400 do OCR gera 1 chamada, e um timeout gera 3.

---

## Fase 2 — Processamento durável (D-01 = A, detalhada em 2026-11-27)

### Decisões de desenho (usuário, 2026-11-27)
| Tema | Escolha |
|---|---|
| Estado do job | **Tabela nova** `ProcessingJob`. `OrchestrationRun`/`TaskExecution` continuam como trilha de auditoria e dashboard; o job aponta para o `run_id`. |
| Mecanismo | **Tabela própria + `SELECT … FOR UPDATE SKIP LOCKED`**. Sem lib nova (procrastinate exige psycopg3; nenhuma conhece django-tenants). |
| Escopo | **Fila global no schema `public`** (app em `SHARED_APPS`), com a coluna `tenant_schema`. |
| Retry transitório | **5 tentativas**, reagendadas por `run_after` (sem `sleep` na thread): 30 s, 2 min, 8 min e 30 min, com ±20% de jitter. Erro permanente vai direto para `failed`. Perder o heartbeat conta como tentativa. |
| Documentos em processamento na troca | **Comando de backfill** `enqueue_pending_documents`, idempotente, que roda uma vez no deploy. |
| Rotas síncronas | **Retry de etapa e reprocess de OCR passam para a fila** (202). O OCR manual e o langextract manual continuam síncronos. |
| Bugs incluídos | Status do documento na falha definitiva, e duplicado por sha256. |

### Estado atual (dev @ 904ab330, conferido em 2026-11-27)
- `documents/services/processing_queue.py`: um `ThreadPoolExecutor` (`DOCUPARSE_PROCESSING_WORKERS`, padrão 2).
  `submit_document_processing` roda `ocr_task` e `extraction_task` **na mesma thread**, dentro de um
  `orchestration_run("document_processing")`. `submit_erp_dispatch` chama `consume_erp_integration_requested`.
  `submit_document_langextract` não tem chamador fora dos testes (código morto).
- Quem chama: `views.py:287` (`document_received_event_view`, fora de `atomic`, depois do commit de
  `consume_document_received`) e `erp_publisher.py:89`.
- **Bug:** o `@task` nunca levanta exceção. Quando o OCR ou a extração falham, o documento fica em
  `RECEIVED` com o run `FAILED` (`_mark_document_failed` só roda para erros de antes das tasks).
- **Bug:** o duplicado é detectado por `original_filename` (`event_consumers.py:65`), sem trava. O
  `sha256` vem do backend-com e já tem índice (`models.py:57`), mas não é usado.
- `retry_step` (`process_dashboard.py:576`) é síncrono e confere "já existe run RUNNING" sem trava (`:600`).
- `transition_to` (`models.py:84`) é um `save` simples. Não existe tratamento de SIGTERM em lugar nenhum
  do core. O gunicorn roda com 1 worker por causa do pool (`entrypoint.sh`).
- O comentário em `settings.py:207-208` ("threads renovam a conexão sozinhas") está errado.

### Ordem e dependências
```
AR-30 ──┬─► AR-31 ─┐
        └─► AR-32 ─┴─► AR-33 ─► AR-34 ─► AR-35 (código + k8s) ─► deploy
AR-36: testes de ponta a ponta, escritos depois de AR-34 (cada AR traz os seus testes unitários)
```
AR-31 e AR-32 são independentes entre si. Uma AR por sessão. Até o AR-34, tudo fica atrás da flag
`DOCUPARSE_PROCESSING_MODE=thread|queue` (padrão `thread`), para dar para mergear em `dev` sem mudar o
comportamento.

---

### AR-30 · Modelo `ProcessingJob` e app `jobqueue` ⚠️ (migration nova)
- **Escopo:** um app novo `jobqueue` em `SHARED_APPS` (as tabelas ficam só no `public`). Modelo
  `ProcessingJob`:
  - `id` (BigAutoField), `tenant_schema` (CharField 63), `document_id` (UUID, sem FK: o documento
    fica em outro schema), `step` (`ocr` · `extraction` · `erp_dispatch`), `status` (`queued` ·
    `running` · `done` · `failed` · `cancelled`);
  - `attempts`, `max_attempts`, `run_after`, `locked_by`, `locked_at`, `heartbeat_at`, `finished_at`;
  - `last_error_type`, `last_error_message`, `orchestration_run_id` (CharField 36, o `run_id` do
    orchestrator), `triggered_by`, `payload` (JSON: por exemplo, o evento do ERP), `created_at` e `updated_at`.
  - Restrições: `UniqueConstraint(tenant_schema, document_id, step, condition=status IN (queued, running))`,
    que dá a idempotência do enqueue. Índice parcial `(run_after, id) WHERE status='queued'`
    (claim) e índice `(status, heartbeat_at)` (recuperação).
  - Política por etapa, num dicionário em código (não no banco): `ocr` e `extraction` com
    `max_attempts=5`; `erp_dispatch` com `max_attempts=1` (**nunca reenviar à Superlógica
    automaticamente**).
- **Arquivos:** `backend-core/jobqueue/{__init__,apps,models,policy}.py`,
  `jobqueue/migrations/0001_initial.py` (**só criar**; nenhuma migration existente muda), `core/settings.py`
  (`SHARED_APPS`).
- **Aceite:** `migrate_schemas --shared` cria a tabela só no `public`; `migrate_schemas` (tenants)
  não cria nada; `makemigrations --check` limpo; um segundo job ativo para o mesmo
  `(tenant, documento, etapa)` viola a constraint.
- **Testes:** `jobqueue/tests/test_models.py` (constraint parcial: duplicado ativo falha, e
  duplicado com `done`/`failed` passa; tabela ausente nos schemas de tenant).
- **Depende de:** nada. Perguntar antes de rodar a migration em hml.
- **Como ficou (2026-11-27, `feat/ar-30-processingjob`):** duas mudanças em relação ao escopo acima,
  decididas pelo usuário. O índice de recuperação é **parcial**, `(heartbeat_at) WHERE status='running'`
  (`jobqueue_recovery_idx`). Entraram três CheckConstraints (`jobqueue_valid_step`, `jobqueue_valid_status`
  e `jobqueue_attempts_within_max`), porque o worker escreve por SQL cru. Os valores dos choices são
  minúsculos e `max_attempts` não tem default (o enqueue do AR-31 copia de `policy_for(step)`). Nomes
  para usar no AR-31: a constraint do `ON CONFLICT` é `jobqueue_one_active_job_per_step`, e o índice do
  claim, `jobqueue_claim_idx`.

### AR-31 · `enqueue` transacional e rotas que enfileiram
- **Escopo:**
  - `jobqueue/services.py:enqueue(document, step, *, triggered_by, payload=None, run_after=None)`.
    Lê o tenant de `connection.tenant` e faz `INSERT … ON CONFLICT DO NOTHING` sobre a constraint
    parcial, devolvendo o job ativo existente. Usa a conexão e a transação correntes: o
    `search_path` do django-tenants inclui o `public`, então o job e o documento entram no mesmo commit.
  - `document_received_event_view`: o enqueue de `ocr` vai para **dentro** do `atomic` de
    `consume_document_received` (o job só existe se o documento existir, e vice-versa).
  - `publish_erp_integration_requested`: troca `submit_erp_dispatch` por `enqueue(step="erp_dispatch",
    payload=event)` na mesma transação do `transition_to(ERP_INTEGRATION_REQUESTED)`. Com
    `SuperlogicaMode.DISABLED` continua sem enfileirar (armadilha conhecida, não mudar).
  - `retry_step` e `document_reprocess_ocr_view`: enfileiram e respondem **202** com o `job_id`.
    O `RetryAlreadyRunningError` passa a sair da constraint (job ativo já existe → 409), sem a
    checagem por run RUNNING. O OCR manual (`document_process_ocr_view`) e o langextract manual
    continuam síncronos.
  - Flag `DOCUPARSE_PROCESSING_MODE` (`thread` | `queue`, padrão `thread`): em `thread`, tudo
    segue como hoje. Ela some no AR-34.
- **Arquivos:** `jobqueue/services.py`, `documents/views.py` (`:269-287`, `:373`, `:953`),
  `documents/services/erp_publisher.py:89`, `documents/services/process_dashboard.py:576-600`,
  `core/env.py` (flag), `.env.example`, `docs/TECHNICAL.md`.
- **Aceite:** com a flag em `queue`, um evento document-received gera exatamente 1 documento e 1
  job `ocr` numa transação (um rollback forçado não deixa nenhum dos dois); evento repetido não
  duplica o job; o retry de uma etapa com job ativo responde 409; o frontend aceita o 202 do retry
  e do reprocess (conferir `modules/processes` e a tela do documento: hoje esperam o resultado
  síncrono?).
- **Testes:** `jobqueue/tests/test_enqueue.py`; ajustes em `documents/tests/test_api.py:133`
  (hoje faz patch de `submit_document_processing`), `test_erp_flow.py:129` e
  `test_process_dashboard_api.py`.
- **Depende de:** AR-30.
- **Nota do AR-32:** o `enqueue` já existe (`jobqueue/services.py`, devolve `(job, created)` e aceita
  `tenant_schema` e `orchestration_run_id`). O worker abre sempre o run `document_processing`
  (`jobqueue/dispatch.py:DOCUMENT_RUN_NAME`); para o retry de etapa manter o nome `retry_<step>` no
  dashboard, o AR-31 precisa passar o nome do run pelo job (por exemplo, `payload["run_name"]`) e
  ajustar o `dispatch`.
- **Como ficou (2026-11-28, commit em `dev`):** desenho aprovado pelo usuário, com as recomendações.
  (1) A flag é lida em `core/settings.py` por `core/env.py:env_choice` (valor inválido →
  `ImproperlyConfigured`), e as rotas a consultam a cada chamada com `jobqueue.services.queue_mode()`.
  (2) O nome do run vai em `payload["run_name"]`: `dispatch.run_name_for` o lê, e o encadeamento
  ocr → extraction o herda. Assim, **o `retry_ocr` em fila encadeia a extração** no mesmo run
  `retry_ocr` (em `thread`, o retry de OCR roda só o OCR). (3) O 409 do retry e do reprocess sai de
  **qualquer** job ativo de `ocr` ou `extraction` do documento (`services.active_job`, checado antes
  do enqueue), e não só da mesma etapa. A constraint cobre a corrida na mesma etapa. O corpo é
  `{detail, job_id}`. (4) O reprocess usa o run `document_processing` e já manda `payload={"force":
  true}`, que o AR-33 vai ler. O `REJECTED → RECEIVED` fica no mesmo `atomic` e volta num 409.
  (5) O 202 é `{job_id, status, step, document_id}`. O front não precisou mudar: o reprocess
  (`useDocumentMutations.ts`) ignora o corpo, e o retry de etapa não tem chamador no front.
  No ERP, `transition_to` e `enqueue` vão para um `atomic` próprio (vira savepoint se já houver
  transação). Com um job `erp_dispatch` ativo, só loga `erp_dispatch_already_active`. Os
  `triggered_by` dos jobs são `document.received`, `erp.integration.requested`, `reprocess_ocr` e o
  username do retry.

### AR-32 · Comando `run_worker`
- **Escopo:** `manage.py run_worker [--concurrency 2] [--poll-interval 2] [--steps ocr,extraction,erp_dispatch]`.
  - **Claim** no `public`: `UPDATE … SET status='running', attempts=attempts+1, locked_by=<host:pid:thread>,
    locked_at=now(), heartbeat_at=now() WHERE id = (SELECT id … WHERE status='queued' AND run_after<=now()
    ORDER BY run_after, id FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING …`.
  - **Execução:** `connection.set_tenant(<Tenant de tenant_schema>)` e despacho por `step` para as
    funções de hoje (`process_document_ocr`, `auto_extract_after_ocr`,
    `consume_erp_integration_requested`) via `ocr_task`/`extraction_task` com `max_attempts=1`: quem
    repete é a fila, não o tenacity. O `@task` precisa expor a classe do erro (transitório,
    permanente ou nenhum) ao worker, sem deixar de nunca levantar. Ajustar em
    `shared/docuparse_orchestrator/decorators.py` e em `context.py`, que precisa **retomar** um
    run existente (a etapa `extraction` continua o run aberto pelo `ocr`).
  - **Encadeamento:** o `ocr` concluído com sucesso grava o resultado e enfileira `extraction` na
    mesma transação. A `extraction` não enfileira nada (o documento fica em `VALIDATION_PENDING`).
  - **Resultado:** sucesso → `done`; transitório com `attempts < max_attempts` → `queued` com
    `run_after = now() + backoff(attempts)`; permanente ou esgotado → `failed` (o efeito no documento
    vem no AR-33).
  - **Heartbeat:** uma thread atualiza `heartbeat_at` a cada 15 s para os jobs deste processo. Ela
    também grava `/tmp/worker-alive` (para a liveness do AR-35).
  - **SIGTERM/SIGINT:** para de fazer claims, espera os jobs em curso até
    `DOCUPARSE_WORKER_SHUTDOWN_GRACE` (padrão 330 s: o OCR tem timeout de 300 s,
    `ocr_client.py:43`) e sai com 0. O job que não terminou fica `running` sem heartbeat e
    volta pela recuperação do AR-34.
  - **Conexões:** cada thread usa a própria conexão, com `close_old_connections()` antes de cada
    job e `connection.close()` no fim (mesma regra de `_with_fresh_connection`), e `logger.exception`.
    Uma tabela inexistente (worker subindo antes da migration) gera log e espera, não crash.
  - Entrypoint: novo modo `worker` em `entrypoint.sh` (`uv run python manage.py run_worker "$@"`).
- **Arquivos:** `jobqueue/worker.py`, `jobqueue/backoff.py`, `jobqueue/management/commands/run_worker.py`,
  `shared/docuparse_orchestrator/{decorators,context}.py`, `entrypoint.sh`.
- **Aceite:** dois workers em paralelo nunca pegam o mesmo job; um 503 reagenda com o backoff
  certo; um 400 vai para `failed` com 1 tentativa; com SIGTERM no meio de um job, o worker termina
  o job e sai; o tenant certo é usado (o job do tenant A não enxerga o B).
- **Testes:** `jobqueue/tests/test_worker.py` (claim concorrente com duas conexões em
  `TransactionTestCase`, backoff, classificação do erro, troca de schema, SIGTERM simulado
  com `threading.Event`); `shared/tests` para o decorator e o run retomado.
- **Depende de:** AR-30 (não depende do AR-31: dá para testar enfileirando direto).
- **Como ficou (2026-11-27, `feat/ar-32-run-worker`):** desenho aprovado pelo usuário, com as seis
  recomendações. (1) O AR-32 já criou `jobqueue/services.py:enqueue(document, step, *, triggered_by,
  payload, run_after, orchestration_run_id, tenant_schema) -> (job, created)`, usado no encadeamento
  ocr → extraction; o AR-31 só o liga às rotas. (2) O `TaskExecution.attempt` grava a tentativa do job,
  via contextvar `current_attempt_override`. (3) Cada job fecha o run `document_processing` ao terminar,
  e a tentativa seguinte (ou a extração) o reabre com `orchestration_run(..., resume=True)`; deixar o run
  aberto durante o backoff faria o sweeper fechá-lo. (4) `erp_dispatch` chama
  `consume_erp_integration_requested(job.payload)` sem run nem `@task`, como o pool. (5) A liveness
  (`/tmp/worker-alive`) só depende das threads vivas, não do banco. (6) Erro fora do `@task` conta como
  transitório; tenant inexistente é permanente (`TenantNotFound`).
  Outras escolhas: o `TaskError` ganhou `retryable` (True quando a exceção está em `retry_on`); as tasks
  da fila são `ocr_job_task`/`extraction_job_task` (`max_attempts=1`), e `ocr_task`/`extraction_task`
  não mudaram; o `run_id` nasce no claim do `ocr` (um `CASE` no próprio UPDATE); o claim filtra
  `attempts < max_attempts` (sem isso, um job fora da regra violaria a CHECK a cada claim) e compara
  `run_after` com o relógio do Python, o mesmo do enqueue, porque o `now()` do Postgres numa transação é
  o horário do BEGIN; a finalização confere `status='running' AND locked_by=<eu>` e não sobrescreve
  nem encadeia se a recuperação já tiver mexido no job. Achados no caminho: o Django desliga a
  decodificação de jsonb do psycopg2, então o `payload` lido por SQL cru chega como texto (o worker faz
  `json.loads`); e o `uv run` repassa o sinal ao python, então um SIGTERM ao grupo chega duas vezes.
  Por isso, um segundo sinal só força a saída se vier mais de 2 s depois do primeiro.

### AR-33 · Idempotência por `(documento, etapa)` e efeito no documento
- **Escopo:**
  - **OCR idempotente:** se `raw_text_uri` existe e o objeto está no storage, o job `ocr` não chama
    o backend-ocr; só garante `OCR_COMPLETED` e enfileira `extraction`. Exceção: o reprocess
    explícito, que passa `payload={"force": true}`.
  - **Extração idempotente:** se `metadata.extraction.state == "completed"` e não houver `force`,
    o job termina `done` sem chamar o LLM.
  - **Transições com trava:** `transition_to` ganha uma variante `transition_locked(expected_from=…)`
    com `select_for_update`, e o worker a usa. Se o status mudou (alguém aprovou ou rejeitou no meio
    do caminho), o job termina `cancelled` com motivo, sem sobrescrever.
  - **Falha definitiva** (permanente ou esgotada): `ocr` → documento `OCR_FAILED`, com `error_type`
    e mensagem no metadata; `extraction` → `metadata.extraction.state="failed"`, status inalterado
    (como faz o sweeper); `erp_dispatch` → o caminho de `ERP_FAILED` que já existe. Isso fecha o bug
    do documento parado em `RECEIVED`.
  - **Duplicado por sha256:** em `consume_document_received`, `pg_advisory_xact_lock(hashtext(schema
    || ':' || sha256))` seguido de `exists(sha256=…)`. Quando o sha256 vier vazio, cai para a checagem
    por nome. **Sem índice único** (seria migration em tabela existente, e prod pode já ter
    duplicados). Mudança de comportamento: o mesmo arquivo com outro nome passa a ser duplicado, e
    arquivos diferentes com o mesmo nome deixam de ser. Validar com o usuário na implementação.
- **Arquivos:** `documents/services/ocr_processor.py` (`:64`, `:138`, `:192`, `:270`),
  `documents/models.py:84`, `documents/services/event_consumers.py:55-80`, `jobqueue/worker.py`.
- **Aceite:** um job `ocr` repetido depois do sucesso não chama o backend-ocr (mock com 0
  chamadas); dois envios concorrentes do mesmo arquivo criam 1 documento; um erro permanente deixa
  o documento em `OCR_FAILED`; uma aprovação durante a extração não é sobrescrita.
- **Testes:** `jobqueue/tests/test_idempotency.py`, `documents/tests/test_duplicate_sha256.py`
  (duas conexões), ajustes em `test_classification_pipeline.py`.
- **Depende de:** AR-32.
- **Como ficou (2026-11-28, commit em `dev`):** desenho aprovado pelo usuário, com as cinco
  recomendações.
  (1) **Pré-checagem** em `jobqueue/dispatch.py:precheck`, antes do `@task` e fora do run (um job
  pulado não grava `TaskExecution`). Documento inexistente segue para o `@task`, que falha como antes.
  (2) **Status permitidos** (`ocr_processor.OCR_JOB_EXPECTED_FROM` / `EXTRACTION_JOB_EXPECTED_FROM`):
  `ocr` em RECEIVED, OCR_FAILED, OCR_COMPLETED ou VALIDATION_PENDING; `extraction` em OCR_COMPLETED ou
  VALIDATION_PENDING. Fora disso, o job termina `cancelled` (`last_error_type=DocumentStatusChanged`),
  sem efeito nem encadeamento.
  (3) **Trava:** `Document.lock_expecting(expected_from)` (`select_for_update` + conferência, levanta
  `DocumentStatusChanged`) e `Document.transition_locked(expected_from, status)`. Só a fila trava:
  `ocr_job_task`/`extraction_job_task` passam `guard_from` a `process_document_ocr` e
  `auto_extract_after_ocr`, que gravam o resultado num `atomic` com a trava. O modo thread e os
  endpoints síncronos não mudam. Na extração cancelada, nada do LLM é gravado e
  `metadata.extraction.state` vira `"cancelled"` (o metadata é relido antes).
  (4) **OCR idempotente:** com `raw_text_uri` e `storage.exists` (um HEAD no S3; erro conta como
  ausente), não chama o backend-ocr e só leva RECEIVED/OCR_FAILED a OCR_COMPLETED. **Extração
  idempotente:** `state == "completed"` termina `done`. `payload["force"]` (`services.FORCE_KEY`)
  desliga as duas.
  (5) **`force`:** o reprocess e o retry de etapa em fila mandam `force=true` (o retry passou a
  mandar). O `ocr` com `force` repassa o `force` à extração encadeada, porque o texto mudou.
  (6) **Falha definitiva** (`jobqueue/effects.py:apply_failure_effect`), no `_finalize`, na mesma
  transação do `failed` e só se a guarda `locked_by` pegou: `ocr` → `record_ocr_failure`
  (OCR_FAILED a partir de RECEIVED/OCR_FAILED; documento já avançado só ganha o motivo em
  `metadata.processing_error`, com `job_id` e `attempts`); `extraction` → `record_extraction_failure`
  (state `failed` se não estiver `completed`); `erp_dispatch` → `apply_outcome("erp.failed", …)`
  com `internal_error`, retentável e `outcome_unknown`, só com o documento em
  ERP_INTEGRATION_REQUESTED e payload válido. Sem tenant (`TenantNotFound`), nada. **Só a fila**: o
  modo thread segue deixando RECEIVED, e o sweeper o leva a OCR_FAILED.
  (7) **Duplicado por sha256** (`event_consumers._reject_duplicate`): advisory lock por
  `(schema, sha256)` + `exists(sha256=…)`, em **qualquer status** (inclusive REJECTED). A mensagem
  cita o nome do documento existente. Sem sha256 (o contrato aceita `None`, não string vazia), cai
  para o nome. Comportamento validado pelo usuário.
  Testes: `jobqueue/tests/test_idempotency.py` (22), `documents/tests/test_duplicate_sha256.py` (7,
  incluindo duas threads num `TransactionTestCase` que cria e derruba o tenant). Em `test_worker.py`,
  os testes de extração põem o documento em OCR_COMPLETED antes (o OCR mockado não muda o status), e
  `test_enqueue.py` espera o `force` no payload do retry. `test_classification_pipeline.py` não
  precisou mudar.

### AR-34 · Recuperação por heartbeat, backfill e remoção do pool
- **Escopo:**
  - **Reaper** no próprio worker, a cada 30 s: jobs `running` com `heartbeat_at < now() - lease`
    (`DOCUPARSE_JOB_LEASE_SECONDS`, padrão 120) voltam a `queued` com backoff se `attempts <
    max_attempts`; se não, vão a `failed` (`error_type=HeartbeatLost`) com o efeito do AR-33. O
    `erp_dispatch` **nunca** volta para a fila: vai para `failed`/`ERP_FAILED`, porque não se sabe se
    a Superlógica recebeu; o reenvio é o manual que já existe. O reaper usa `SKIP LOCKED`, então
    vários workers não brigam.
  - **Backfill** `manage.py enqueue_pending_documents [--tenant] [--dry-run]`: por tenant, fecha os
    runs `RUNNING` sem job ativo, enfileira `ocr` para documentos `RECEIVED` sem `raw_text_uri` e
    enfileira `extraction` para `metadata.extraction.state="running"` ou para `OCR_COMPLETED` sem
    extração. É idempotente (a constraint barra o repetido) e sai com 1 se algum tenant falhar.
  - **Remover o pool:** sai `processing_queue.py` inteiro (`submit_*`, `_executor`,
    `_with_fresh_connection`, o morto `submit_document_langextract`) e a flag
    `DOCUPARSE_PROCESSING_MODE`. Corrigir o comentário de `settings.py:207-208`. O gunicorn pode
    passar a ter mais de 1 worker (`GUNICORN_WORKERS`, padrão 2), e sai o comentário do
    `entrypoint.sh`.
  - **Sweeper** (`processing_recovery.py`): passa a ignorar documentos com job ativo e runs ligados a
    um job `running`. Continua como defesa para o que ficar fora da fila (documento sem job) e para
    a extração presa. Ganha a métrica e o log "job queued mais antigo há X min" (base do alerta do AR-73).
  - **CronJob do sweeper:** fica, mas a cada 30 min em vez de 10, com `--older-than-minutes 60` (o
    reaper cobre os jobs em 2 min). Reavaliar a remoção depois de um ciclo de release sem
    achados. A mudança é só no `schedule`/`args` de `cronjob.yaml` (branch k8s do AR-35).
- **Arquivos:** `jobqueue/reaper.py`, `jobqueue/management/commands/enqueue_pending_documents.py`,
  remoção de `documents/services/processing_queue.py` e `documents/tests/test_processing_queue.py`
  (os casos úteis migram para `jobqueue/tests`), `documents/services/processing_recovery.py`,
  `core/settings.py`, `entrypoint.sh`, `docs/TECHNICAL.md`, `docs/architecture.md` (AR-15 se ainda
  não estiver feito).
- **Aceite:** um worker morto com `kill -9` no meio de um job → outro worker retoma em até lease
  + 30 s, e `attempts` sobe; `erp_dispatch` órfão vira `ERP_FAILED`, não reenvio; o backfill rodado
  duas vezes enfileira uma vez só; `grep -r submit_document_processing` vazio.
- **Testes:** `jobqueue/tests/test_reaper.py`, `jobqueue/tests/test_backfill.py`, ajustes em
  `documents/tests/test_processing_recovery.py`.
- **Depende de:** AR-31, AR-32 e AR-33.
- **Como ficou (2026-11-28, commit em `dev`):** desenho aprovado pelo usuário, com as seis
  recomendações.
  (1) **Reaper** em `jobqueue/reaper.py:reap_expired`, numa **thread própria** do worker
  (`Worker._reaper_loop`/`reaper_tick`), a cada `DOCUPARSE_JOB_REAPER_INTERVAL` s (padrão 30). **Lease
  único** `DOCUPARSE_JOB_LEASE_SECONDS` (padrão 120) para todas as etapas: o heartbeat roda em
  thread separada da que executa o job, então o OCR de 300 s continua batendo. Um job por transação:
  `SELECT … WHERE status='running' AND COALESCE(heartbeat_at, locked_at, updated_at) <
  clock_timestamp() - lease … FOR UPDATE SKIP LOCKED LIMIT 1`. Com tentativas sobrando → `queued`
  com `backoff_seconds(attempts)` e `last_error_type=HeartbeatLost`; esgotado → `failed` +
  `apply_failure_effect` com o tenant setado na mesma transação; `erp_dispatch` sempre `failed`
  (ERP_FAILED). O run `RUNNING` do job é fechado como `FAILED` nos dois casos. Erro no efeito desfaz
  só aquele job (fica `running`, pulado no resto da passada, tentado na próxima). Tenant inexistente
  → só `failed`. O `_finalize` do worker antigo perde a guarda `locked_by` e não encadeia.
  `worker.job_from_row` passou a ser compartilhado pelo claim e pelo reaper.
  (2) **Backfill** `manage.py enqueue_pending_documents [--tenant] [--dry-run]
  [--run-older-than-minutes 10]` (`jobqueue/backfill.py`): fecha runs `RUNNING` sem job ativo e
  **iniciados há mais de 10 min** (protege um langextract manual em curso; fora do tasks.md
  original), enfileira `ocr` para RECEIVED sem `raw_text_uri` e `extraction` para `state="running"`
  em OCR_COMPLETED/VALIDATION_PENDING e para OCR_COMPLETED sem `ExtractionResult` e **sem `state`**:
  uma extração `failed` não volta sozinha (decisão de implementação: refazer a chamada paga é do
  operador). Sem `force`, `triggered_by="backfill"`. Roda **à mão ou num Job do k8s depois do
  rollout**, não no initContainer `release` (o manifesto vai no AR-35).
  (3) **Pool e flag removidos:** `processing_queue.py`, `test_processing_queue.py`,
  `DOCUPARSE_PROCESSING_MODE`, `queue_mode()`, `core/env.py:env_choice` (e `core/tests/test_env.py`),
  o `retry_step` síncrono, `ocr_task`/`extraction_task` (só o pool usava; a fila usa os `*_job_task`)
  e `ocr_processor.current_step`/`reset_step`. **O endpoint `process-ocr` saiu** (sem chamador; o
  langextract manual continua síncrono). `settings.py` (comentário do `CONN_HEALTH_CHECKS`),
  `entrypoint.sh` (`--workers "${GUNICORN_WORKERS:-2}"`, sem o comentário do pool) e `.env.example`
  (sem `DOCUPARSE_PROCESSING_*`, com `DOCUPARSE_JOB_LEASE_SECONDS`, `DOCUPARSE_JOB_REAPER_INTERVAL`,
  `DOCUPARSE_WORKER_SHUTDOWN_GRACE` e `GUNICORN_WORKERS`). **Compose:** serviço novo
  `backend-core-worker` (sem ele nada processa localmente).
  (4) **Sweeper:** ignora documentos com job ativo (`queued`, inclusive em backoff, ou `running`) e
  runs referenciados por job ativo do tenant. Loga `jobqueue_oldest_queued | minutes=X | count=N`
  (job `queued` com `run_after` vencido mais antigo, global) no início do comando. Só log: o core não
  tem métricas OTel (gauge no AR-73). O CronJob `*/30` com `--older-than-minutes 60` fica para a
  branch k8s do AR-35.
  (5) **Testes do modo thread:** os 9 do pool saíram; `test_process_dashboard_api.py`, `test_api.py`,
  `test_erp_flow.py`, `test_enqueue.py` e `test_document_pipeline_integration.py` migraram para a
  fila (helpers que enfileiram e drenam com `claim_next`/`run_job`). Os testes de retry do AR-27
  passaram a contar as tentativas do job (ConnectTimeout: 5 chamadas, não 3). Os dois testes de
  `process-ocr` chamam o serviço direto.
  **Mudança visível:** a falha definitiva de OCR agora leva o documento a OCR_FAILED na hora (efeito
  do AR-33, antes só em `queue`), e no dashboard ele sai do filtro "pending" e fica só em "fail".
  O span `jobqueue.<step>` não tem mais `Link` com a requisição de origem (o pool usava
  `capture_current_span_link`).
  **Risco aceito:** banco fora por mais que o lease devolve um job vivo à fila; a chamada paga pode
  rodar duas vezes, e o `run_step` do worker antigo pode gravar o documento antes da guarda.

### AR-35 · Deployment `docuparser-core-worker` (compose e k8s) ⚠️
- **Compose:** **já feito no AR-34** (serviço `backend-core-worker`, `command: ["worker"]`, mesmas
  âncoras do `backend-core`, `depends_on` no release, postgres, minio, backend-ocr e
  langextract-service). Falta validar com `docker compose config` no scratchpad.
- **k8s** (repo `innovox-kubernetes-deployments`, branch nova empilhada em
  `chore/docuparser-probes-resources` e `chore/docuparser-core-release`):
  `apps/docuparser/{hml,prod}/docuparser-core/worker-deployment.yaml`. Fica em `docuparser-core/`
  para pegar o `sed` da tag (`ci/ar-70-cronjob-image-tag` estende o sed a `docuparser-core/*.yaml`).
  - `replicas: 1` (escala depois; a fila aguenta N), mesma imagem, `args: ["worker"]`, `envFrom`
    igual ao do web (`docuparser-config`, `docuparser-secrets` e `docuparser-events-config`,
    enquanto existir). Sem Service nem Ingress e sem initContainer: a migration fica no
    initContainer do web, e o worker espera a tabela (AR-32).
  - `terminationGracePeriodSeconds: 360` (o grace de 330 s do worker + folga). O kubelet manda
    SIGTERM, o worker termina o job em curso e sai.
  - **Probes:** sem HTTP. `livenessProbe` por `exec`, que confere se `/tmp/worker-alive` foi tocado
    há menos de 90 s (`periodSeconds: 30`, `failureThreshold: 3`). `startupProbe` com o mesmo comando
    e até 3 min. Sem readiness (o worker não recebe tráfego).
  - **Resources:** mesmo padrão do AR-05 — `requests: cpu 100m, memory 384Mi`, `limits: memory 1Gi`,
    sem limite de CPU. O worker segura arquivos e o texto do OCR em memória: medir com `kubectl top`
    depois de uma semana.
  - Web: a env `GUNICORN_WORKERS` (2) entra na ConfigMap junto com esta branch.
  - CronJob (AR-34): `schedule: "*/30 * * * *"` e `--older-than-minutes 60` em
    `docuparser-core/cronjob.yaml` (hml e prod, sobre `chore/docuparser-sweep-cronjob`).
  - Env opcionais do worker (padrões no código): `DOCUPARSE_JOB_LEASE_SECONDS` (120),
    `DOCUPARSE_JOB_REAPER_INTERVAL` (30), `DOCUPARSE_WORKER_SHUTDOWN_GRACE` (330).
  - Remover `DOCUPARSE_PROCESSING_MODE`/`DOCUPARSE_PROCESSING_WORKERS` das ConfigMaps, se existirem
    (o código não lê mais).
- **Ordem do deploy** (tag com AR-30..34): (1) o web sobe; o initContainer migra o `public` e cria
  `jobqueue_processingjob`; (2) o worker sobe; (3) roda uma vez `kubectl exec deploy/docuparser-core-worker --
  uv run python manage.py enqueue_pending_documents --dry-run`, depois sem `--dry-run`. Se houver
  documentos em thread no pod web antigo durante o rollout, eles ficam `RECEIVED` sem job e o
  backfill os pega. Smoke: upload → job `ocr` → `extraction` → `VALIDATION_PENDING`;
  `kubectl delete pod` do worker no meio de um OCR → o job volta e termina.
- **Rollback:** voltar a tag do web e escalar o worker a 0. Os jobs ficam no banco; o sweeper
  marca os documentos presos.
- **Arquivos:** `docuparse-project/docker-compose.yml`, os dois `worker-deployment.yaml`, os dois
  `cronjob.yaml`, `config-map.yaml` (hml e prod), `docs/TECHNICAL.md`.
- **Aceite:** YAML válido (pyyaml e `kubectl apply --dry-run=client` se houver acesso); `docker
  compose config` validado no scratchpad com `-p docuparse`; merge simulado com as branches k8s
  pendentes sem conflito.
- **Depende de:** AR-34, AR-05 (`chore/docuparser-probes-resources`) e AR-04 (`chore/docuparser-core-release`).
- **Como ficou (2026-11-28, repo k8s sem push; docs em `dev`):** decisões do usuário, todas as
  recomendações. (1) A branch `chore/docuparser-core-worker` @ 7c579fe parte de
  `chore/docuparser-probes-resources` (e não de `main`). (2) O CronJob mudou num commit novo em
  `chore/docuparser-sweep-cronjob` (fd62e76). (3) `GUNICORN_WORKERS: "2"` foi para o `env:` do
  container web, e não para a `config-map.yaml`: só o web usa, e a ConfigMap compartilhada é lida
  também pelo worker, pelo CronJob e pelo release (e mexer nela conflitaria com três branches).
  (4) O backfill roda por `kubectl exec deploy/docuparser-core-worker -- uv run --frozen python
  manage.py enqueue_pending_documents --dry-run` (depois sem `--dry-run`), documentado em
  `docs/TECHNICAL.md`, "Worker da fila no k3s". Não há Job: na pasta sincronizada pelo ArgoCD ele
  seria imutável, e o sed da tag quebraria o sync. Outras escolhas: `strategy: Recreate`; label
  `app: docuparser-core-worker`, para não cair no Service do web; startup 10 s × 18 e liveness
  30 s × 3, com `sh -c 'test $(( $(date +%s) - $(stat -c %Y /tmp/worker-alive) )) -lt 90'`.
  **Achado:** o worker precisa da `docuparser-events-config` (o `erp_dispatch` publica eventos, e o
  AR-10 tirou `DOCUPARSE_EVENT_BUS` da ConfigMap principal). Mergeie `events-config` antes, ou o pod
  fica em `CreateContainerConfigError`. O repo k8s não tinha `DOCUPARSE_PROCESSING_*`, então não
  houve o que remover. `kubectl apply --dry-run` não rodou, por falta de acesso.

### AR-36 · Testes de ponta a ponta da fila
- **Escopo:** `jobqueue/tests/test_durable_pipeline.py`, com backend-ocr e langextract mockados, Postgres real e
  dois tenants:
  1. **Restart no meio:** o worker A pega um `ocr`, morre (sem heartbeat), o reaper devolve o
     job, o worker B conclui; o documento chega a `VALIDATION_PENDING` com 1 chamada de OCR
     cobrada por tentativa e nenhuma depois do sucesso.
  2. **Envio duplo:** o mesmo evento document-received duas vezes em paralelo → 1 documento e 1
     job; o mesmo arquivo com outro nome → duplicado.
  3. **Permanente versus transitório:** 400 → 1 chamada e `OCR_FAILED`; 503 ×2 e depois 200 →
     3 chamadas, `done`, com `run_after` respeitando o backoff (com relógio congelado); 503 ×5 →
     `failed`.
  4. **ERP:** heartbeat perdido em `erp_dispatch` → `ERP_FAILED`, 0 reenvios.
  5. **Isolamento:** o job do tenant A nunca lê nem escreve no schema do B.
  6. **Retry manual:** depois de `failed`, o retry do dashboard cria um job novo (`attempts`
     zerado), e o retry duplicado responde 409.
- **Aceite:** a suíte roda no CI do backend (AR-20) em menos de 2 min.
- **Depende de:** AR-31 a AR-34.
- **Como ficou (2026-11-28, commit em `dev`):** decisões do usuário, todas as recomendações:
  (1) worker A "zumbi" (um `run_job` numa thread, sem heartbeat, com `locked_by` de outro host
  e preso na chamada externa) e worker B como `Worker` real numa thread, com lease de 1 s e
  reaper de 0,2 s; (2) ERP em SANDBOX com o conector real e só o POST da sessão falsa contado;
  (3) o cenário 6 entra. Mock em `requests.request` (o ponto único de `request_json`), então a
  classificação real 400/503 entra no teste. O relógio congelado é um `timezone.now` falso, sem
  freezegun nem time-machine. Os 9 testes rodam em ~35 s. **Os testes acharam dois bugs,
  corrigidos neste AR com o aval do usuário:** (a) o worker que perdeu o lease, ao terminar o
  `@task`, fechava o `OrchestrationRun` e regravava o COMPLETED do outro worker como FAILED (a
  guarda `locked_by` do `_finalize` só protegia job e documento). Agora `ClaimedJob.locked_by`
  vem do claim, e `dispatch._OwnedRunWriter` só fecha o run se o job ainda está `running` com
  esse `locked_by`, com `FOR SHARE` na mesma transação. (b) O mesmo evento document-received
  em paralelo dava `IntegrityError` (500) no segundo envio: `_record_event_once` fazia
  check-then-insert. O create foi para um savepoint; quem perde a corrida relê o evento e recebe
  201 com o mesmo documento. Testes unitários novos: `RunOwnershipTests` em `test_worker.py`
  (3) e a corrida simulada em `test_duplicate_sha256.py`. Ver "Fila durável" no TECHNICAL.md.

### AR-40 · Redis: remover do compose e do k8s
- Só se D-04 = a: junto com o `docuparse_events`. Bloqueada até D-04.

## Fase 3 — Fronteiras

- **AR-50** (D-02) Mover `langextract-service/domain/llm_extractor.py` e os testes para
  `backend-ocr` como `POST /api/v1/extract`.
- **AR-51** O core aponta `LANGEXTRACT_URL` para o backend-ocr (`documents/services/langextract_client.py`).
- **AR-52** Remover o serviço do compose, do k8s e do CI. Atualizar os docs e o CLAUDE.md
  (lista de backends).
- **AR-53** Atualizar as memórias e notas que citam o langextract.

**Como ficou (36ª sessão, 2026-12-02, em `dev`, sem commit e sem deploy).** Desenho aprovado
pelo usuário com as 4 recomendações: (1) o core usa `BACKEND_OCR_URL` e `LANGEXTRACT_SERVICE_URL`
sai; (2) `LANGEXTRACT_MODEL` vira `EXTRACTION_MODEL`, sem fallback; (3) rollout no k8s em dois
passos; (4) só docs vivos.

- **AR-50:** `git mv` de `llm_extractor.py`, `domain/schemas.py` → `domain/extracted_document.py`,
  `api/schemas.py` → `api/schemas/extract_schema.py` (o ocr já tem o pacote `api/schemas/`) e
  dos testes (`tests/test_extract.py`, `tests/test_extract_internal_auth.py`). Rota nova em
  `backend-ocr/api/routes/extract.py`, montada em `/api/v1` com `require_internal_token`; o
  `LLMExtractionError` vira 503/500 na própria rota. Logs `llm_extractor.<evento>` (sem o
  prefixo `langextract.`), `OPENROUTER_APP_NAME` padrão `docuparse-ocr`. Sem `EXTRACTION_MODEL`
  o ocr loga WARNING no startup (o `/ready` não olha). Teste novo: modelo ausente não cai no
  `OPENROUTER_MODEL`. O `opentelemetry-instrumentation-httpx` não veio (o extrator usa urllib).
- **AR-51:** `LangExtractClient.base_url = settings.BACKEND_OCR_URL`, `SERVICE_NAME =
  "backend-ocr-extract"`. Saíram `LANGEXTRACT_SERVICE_URL` do settings, do log de startup e a
  chave `langextract_service` do `/api/ocr/diagnostics` (nenhum consumidor). O nome do cliente e a
  rota manual `…/langextract` ficaram. Teste novo `test_extraction_goes_to_backend_ocr`.
- **AR-52:** pasta `langextract-service/` apagada; compose (o ocr ganhou `EXTRACTION_MODEL`),
  `ci.yaml` (`deploy-langextract` saiu e a ordem virou ocr → core → com, pedido do usuário, para o core novo não chamar um ocr sem `/extract`), `backend-ci.yaml` (ruff e matriz), `.pre-commit-config.yaml`,
  `start_backend.sh`/`stop_backend.sh`, `.env.example`, CLAUDE.md, READMEs e TECHNICAL.md
  (seção "Extração de campos com LLM"). k8s, sem push, a partir de `origin/main`:
  `chore/docuparser-extraction-model` (`01d6d77`, passo 1: `EXTRACTION_MODEL` na ConfigMap de hml e
  prod, langextract continua de pé) e `chore/docuparser-remove-langextract` (`c198ea3`, sobre o
  passo 1: apaga deployment, service, NetworkPolicy e `LANGEXTRACT_*`). **ArgoCD com `prune:
  false`:** depois do passo 2, `kubectl delete` à mão (comandos na mensagem do commit).
- **AR-53:** nota nova `decisions/AR-50..53 - langextract fundido no backend-ocr` e aviso de
  atualização no topo das notas do AR-64, da extração catálogo-only e do AR-68. Specs e notas
  históricas ficaram como estavam.
- **AR-54** Cliente OpenRouter único no backend-ocr: semáforo de concorrência, backoff para
  429/5xx com `Retry-After` e circuit breaker (P8).
- **AR-55** Métrica de tokens e custo por tenant e por documento (atributo de span e
  métrica OTel).
- **AR-60** (D-03a) backend-com: timeout de 2 s → 15–30 s, retry com backoff, e um marcador
  de pendência quando falhar.
- **AR-61** Conferir se o `reconcile_storage` encontra arquivo sem `Document` e o importa.
  Se não, implementar. Agendar via CronJob.
  Desenho aprovado pelo usuário (24ª sessão, 2026-11-30, com as recomendações). **Implementado na 25ª
  sessão** (AR-60 `fe8503e1b`, AR-61 em `dev`; CronJob no k8s #10; no ar em hml e prod com a 0.0.18 desde a 28ª sessão):
  - **AR-60 (com):** retry imediato só para falhas rápidas (conexão recusada/resetada, DNS,
    HTTP 502/503/504): até 3 tentativas, esperas de 0,5 s e 1,5 s, mesmo payload (o core é
    idempotente pelo `event_id`). Timeout (15 s, AR-68) e 4xx não repetem; 409 segue duplicado.
    Se a última tentativa der `timeout` ou `failed`, o com grava
    `documents/{slug}/{id}/pending-core-sync.json` no storage (payload do evento, `tenant_slug`,
    `skip_auto_process`, último status, erro, horário). Falha ao gravar o marcador: ERROR no
    log, e o upload responde como hoje.
  - **AR-61 (core):** comando novo `replay_pending_ingest` (separado do `reconcile_storage`):
    para cada tenant ativo, lista `documents/{slug}/`, pega marcadores com mais de
    `--older-than-minutes` (padrão 5) e, no `tenant_context`: `Document` existe → apaga só o
    marcador; não existe → mesmo caminho do handler (`consume_document_received` + enqueue do
    OCR na mesma transação, respeitando `skip_auto_process` e `DOCUPARSE_AUTO_PROCESS_OCR`) e
    apaga o marcador; duplicado → apaga original e marcador. `--dry-run`; resumo no log. O corpo
    de `document_received_event_view` vira função de serviço usada pela view e pelo comando.
  - **Bug do `reconcile_storage`, incluído:** `storage-to-db` lista `documents/` de todos os
    tenants e confere só o schema atual; com `--delete-orphans` apagaria originais de outros
    tenants. Passa a olhar só `documents/{slug do tenant atual}/`, e objeto com marcador de
    pendência nunca é órfão.
  - **k8s:** CronJob `docuparser-core-replay-pending` a cada 10 min em hml e prod, branch
    `chore/docuparser-replay-pending` a partir de `origin/main`, sem push. Mergear só depois do
    push de `dev` (a 0.0.17 não tem o comando; o sed do CI troca a tag no build).
  - **Testes:** com (retry em 503; sem retry em timeout e 4xx; conteúdo do marcador; falha ao
    gravar o marcador); core (documento existe / não existe / duplicado / marcador recente
    ignorado); reconcile (outro tenant não vira órfão).
- **AR-62** (D-03b, depois) O com envia os bytes ao core, e o core grava no storage e cria
  o documento numa transação. **Feito** (32ª, opção (a): o com só grava no storage quando o core
  não recebe, e o marcador + replay continuam).
- **AR-63** Remover o `_auth` morto do backend-com (A5). **Feito** (26ª sessão, `63291951f`).
- **AR-93** (A7) `POST /api/v1/email/messages` sem autenticação. **Fora desta revisão:** entra no plano próprio da ingestão por e-mail.
- **AR-64** Autenticação por token interno nas rotas do backend-ocr (A3), mais NetworkPolicy
  (AR-74). **Feito e no ar** (27ª sessão, `e879a7aea`; 0.0.18 em `enforce` e NetworkPolicy, k8s #9/#11/#12/#13, em hml e prod na 28ª).
- **AR-94** (A8) O com abre sem `DOCUPARSE_INTERNAL_SERVICE_TOKEN` em qualquer ambiente: usar
  `shared/docuparse_auth` e falhar fechado fora de dev, como o core. **Feito** (30ª sessão, em `dev`).
- **AR-65** (D-07) Definir o dono da classificação. Restringir o classifier do backend-ocr
  à escolha de motor.

## Fase 4 — Operação

- **AR-70** CronJobs: `sweep_stuck_documents`, polls do backend-com (descobrir quem chama
  `/poll` hoje: B3), `reconcile_storage`.
  **Sweeper feito (falta deploy):** `chore/docuparser-sweep-cronjob` (k8s) e `ci/ar-70-cronjob-image-tag`
  (sed do CI em `docuparser-core/*.yaml`).
- **AR-71** Métricas: pipeline de métricas no otel-collector e métricas de negócio
  (documentos por estado, idade do mais antigo em processamento, erros por etapa, 429s).
- **AR-72** `/ready` real: o core checa o banco, e o backend-ocr checa se há pelo menos 1
  motor carregado.
  **Feito** (35ª sessão, em `dev`): o core faz `SELECT 1`; o backend-ocr exige os motores padrão
  (`ENGINE_DEFAULTS`) carregados, não só 1, porque cada um atende um tipo de documento.
- **AR-73** Alertas: fila parada há mais de 15 min, documentos presos, taxa de erro de
  OCR, CrashLoop.
- **AR-74** NetworkPolicy: só o core acessa o backend-ocr, e só o ingress acessa core e com.
  **Metade interna feita** (27ª): `chore/docuparser-ocr-netpol-{hml,prod}`. **AR-74b:** core e com
  só a partir do traefik (`kube-system`) e do próprio namespace, depois de confirmar que nenhum
  outro namespace os chama. **AR-74b em branch** (32ª): `chore/docuparser-core-com-netpol-{hml,prod}`
  (repo k8s, sem push); falta a checagem no cluster antes do merge.
- **AR-75** Backups: `pg_dump` em CronJob, com retenção e teste de restore. Versionamento e
  lifecycle no bucket.
- **AR-76** Dockerfiles de backend com `USER` não-root.
- **AR-77** Frontend Dockerfile: Node 20, `.env` no `.dockerignore`, e deixar claro que é só
  para dev (deploy em Cloudflare Pages).

## Fase 5 — Qualidade contínua

- **AR-80** Front: interceptor de 401 com `/api/auth/refresh` e fila de requisições durante
  o refresh (F1).
- **AR-81** Front: lazy routes por módulo com Suspense e error boundary por módulo (F2).
- **AR-82** Front: remover zustand, clsx, tailwind-merge e react-query-devtools, se
  continuarem sem uso (F4). Alinhar `max-lines` a 150 (F5).
- **AR-83** Front: tirar o estado de servidor do `AppLayout` e passá-lo para o TanStack
  Query (F3).
- **AR-84** Core: dividir `documents/views.py` (988 linhas) por subdomínio, sem mudar as
  URLs (B6).
- **AR-85** Core: renomear `backend-core/models/` (não é app) para `doc_schemas/` ou similar
  (B5). Mudança grande de imports: fazer isolada.
- **AR-86** OpenAPI com drf-spectacular e tipos gerados no front (F6).
- **AR-87** Testes do front em admin, upload e tenant-activation (F7).
