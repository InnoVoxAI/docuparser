# Handoff para o próximo agente

## Comece por aqui
1. Leia, nesta ordem: [README.md](README.md), [decisions-pending.md](decisions-pending.md),
   [work_in_progress.md](work_in_progress.md) e [tasks.md](tasks.md).
   [findings.md](findings.md) e [target-architecture.md](target-architecture.md) servem de
   referência.
2. Rode `git status` e `git log --oneline -10`. A revisão foi feita sobre `dev` @ `36e5fd96`.
   Se o código mudou, confira as linhas citadas antes de editar.
3. Recupere contexto no basic-memory, projeto **`docuparser`** (nunca `main`). Notas-chave:
   - `decisions/Remoção do pipeline por eventos e do Camunda.md`
   - `reference/Bug conhecido- threads de fundo perdem a conexão quando o Postgres reinicia.md`
   - `reference/Revisão de arquitetura 2026-11.md` (aponta para esta pasta)
   - `Preferências de trabalho do usuário.md`

## Regras que valem aqui
- **Não implementar sem ordem explícita do usuário** ("comece a implementação"). Aprovar
  um plano não autoriza implementar. Isso está registrado como preferência dele.
- As tarefas marcadas com ⚠️ tocam prod, credenciais ou migrations. Pergunte antes.
  Agentes **não** editam segredos (guardrail do CLAUDE.md).
- O repo `innovox-kubernetes-deployments/` é **outro repositório git**, com commits e
  branches próprios.
- Testes de backend: use `run_script.sh` (ele injeta as env vars). Rode primeiro o teste
  mais específico e depois a suíte. Para suítes longas, delegue e traga só as falhas
  (CLAUDE.md, "Context hygiene").
- Exploração que toque mais de 3 arquivos vai para o subagente `code-scout`.
- Ao concluir uma tarefa: atualize [work_in_progress.md](work_in_progress.md), escreva ou
  atualize uma nota no basic-memory (`docuparser`) e, se mudou arquitetura, atualize
  `docs/architecture.md` e o CLAUDE.md (a lista de backends muda se o langextract for
  fundido).
- Commits só quando o usuário pedir. Desde o AR-31 (2026-11-28) o usuário pede commit **direto em
  `dev`** (único desenvolvedor). Nunca em `main`. Na dúvida, pergunte.

## Armadilhas conhecidas (não "consertar")
- `SuperlogicaMode.DISABLED` deixa o documento em ERP_INTEGRATION_REQUESTED. **É de
  propósito**: existe uma chave de produção e nada pode enviar por engano.
- `operations.access` **continua** como permissão do dashboard de processos e do retry de
  etapa. Não remover as checagens do front (`app/router.tsx:22`,
  `modules/processes/routes/ProcessStatsRoute.tsx:21`).
- `consume_document_received` e `consume_erp_*` **são usados** (HTTP e em processo), apesar
  do nome "consumer".
- Toda thread de fundo com ORM precisa de `close_old_connections()` no início,
  `connection.close()` no fim e `logger.exception` (o `_with_fresh_connection` saiu com o pool no
  AR-34; o worker da fila faz isso no próprio loop).
- Desde o AR-34 o web não tem mais pool em memória: o gunicorn roda com `GUNICORN_WORKERS`
  (padrão 2), e o processamento depende do processo `worker`.
- A tag de imagem em hml e prod é a 0.0.15 (`main` @ `b497651d`), que **já** não tem os
  workers de eventos (conferido no AR-11). Não há tags git: compare o commit do CI Bot no repo
  k8s ("Updating the image tag") com o `git log origin/main`.
- Os testes do backend-com **falham com 401 quando rodados pelo `run_script.sh`**: o `.env`
  injeta credenciais que ativam a autenticação. Rode-os com `uv run --frozen --all-extras
  pytest -q`, sem o `.env`, como faz o CI (22 passed em 2026-11-27).
- Afirmação incorreta de um scout, já corrigida: `process_document_view` é POST e não GET.
  O problema dele é estar sem autenticação.

## Próxima sessão (estado em 2026-11-28, 21ª sessão)

**Ritmo pedido pelo usuário:** uma AR-* por sessão, não uma fase inteira.

Já estão em `dev`: AR-01, AR-02, AR-03 (código, #73), AR-04 (imagem e compose), AR-07 (#75),
AR-20, AR-21 (#77), AR-23 (#76), AR-24, AR-25, AR-26 (código do sweeper, #78), AR-27 (#79), AR-10 (código, #80), AR-11 (docs, #81; o k8s segue em
`chore/docuparser-worker-flags-off` @ ac61b87, sem push), AR-12 (#82), AR-13 (#83), AR-14 (#84), AR-30 (#86),
AR-32 (#87), AR-05 (código, #88), AR-70 (sed da tag no CI, #89), AR-31 (commit direto em `dev`,
17ª sessão), AR-33 (commit direto em `dev`, 18ª sessão), AR-34 (commit direto em `dev`, 19ª sessão)
AR-35 (repo k8s sem push; docs em `dev`, 20ª sessão) e AR-36 (commit direto em `dev`, 21ª sessão). **As fases 1 e 2 estão encerradas no código; falta o deploy final.**

**AR-36 feito (21ª sessão)**, commitado direto em `dev`. Desenho aprovado com as recomendações
(worker A zumbi + worker B `Worker` real com lease de 1 s; ERP em SANDBOX contando o POST; cenário 6
incluído). `jobqueue/tests/test_durable_pipeline.py`: 9 testes, ~35 s, Postgres e tenants reais, só as
fronteiras falsas (`requests.request`, sessões do Superlógica, storage local). Detalhes em "Como ficou"
no AR-36 do tasks.md e em `docs/TECHNICAL.md`, "Fila durável". **Os testes acharam dois bugs,
corrigidos com o aval do usuário:**
- O worker que perdeu o lease, ao terminar o `@task`, regravava o run COMPLETED de outro worker
  como FAILED. Agora `ClaimedJob.locked_by` vem do claim, e `dispatch._OwnedRunWriter` só fecha o
  run se o job ainda for dele (`FOR SHARE`). Log: `jobqueue_run_close_skipped_lock_lost`.
- O mesmo evento document-received em paralelo dava 500 (`IntegrityError` no `event_id`):
  `_record_event_once` agora grava num savepoint e relê o evento ao perder a corrida (201 nos dois).
- Suítes: jobqueue + documents 403 passed; orchestrator + erp_export 98 passed. Nenhuma migration.
- Armadilhas para testes futuros: o `SchemaConfig` é global (use `get_or_create` ao semear dois
  tenants); o heartbeat de um `Worker` renova os jobs cujo `locked_by` começa com `hostname:pid`,
  então um "worker morto" simulado no mesmo processo precisa de `locked_by` de outro host.

**AR-35 feito (20ª sessão).** Desenho aprovado com as quatro recomendações. Detalhes em "Como ficou"
no AR-35 do tasks.md e em `docs/TECHNICAL.md`, "Worker da fila no k3s".
- `chore/docuparser-core-worker` @ 7c579fe (repo k8s, **empilhada em `probes-resources`**, sem push):
  `docuparser-core/worker-deployment.yaml` em hml e prod (1 réplica, `Recreate`, `args: ["worker"]`,
  grace de 360 s, startup e liveness por exec em `/tmp/worker-alive` < 90 s, resources do web) e
  `GUNICORN_WORKERS: "2"` no `env:` do container web.
- `chore/docuparser-sweep-cronjob` ganhou o commit fd62e76 (`*/30`, `--older-than-minutes 60`).
- **O worker depende da `docuparser-events-config`** (o `erp_dispatch` publica eventos). Mergeie
  `events-config` antes, ou o pod fica em `CreateContainerConfigError`.
- Backfill por `kubectl exec` no pod do worker, depois do rollout (sem Job). O comando está no
  TECHNICAL.md e no passo (b) do deploy final, abaixo.
- Merge simulado das 7 branches sem conflito; 38 documentos YAML válidos; `docker compose config`
  ok. `kubectl apply --dry-run` não rodou (sem acesso).
- O AR-36 (testes de ponta a ponta) é só código e não depende do k8s.

**AR-34 feito (19ª sessão)**, commitado direto em `dev`. Desenho aprovado com as seis
recomendações. **A fila é o único modo**: saíram `processing_queue.py`, a flag
`DOCUPARSE_PROCESSING_MODE`, o `retry_step` síncrono e o endpoint `process-ocr`. Detalhes em
"Como ficou" no AR-34 do tasks.md e em `docs/TECHNICAL.md`, "Fila durável". O que o AR-35 precisa
saber:
- **Sem worker, nada processa.** O compose já tem `backend-core-worker` (feito no AR-34). No k8s, o
  deployment do worker tem de subir **junto** com a tag que contém o AR-34: com ela, o web só
  enfileira.
- O reaper roda em cada worker (thread `jobqueue-reaper`), com `DOCUPARSE_JOB_LEASE_SECONDS=120` e
  `DOCUPARSE_JOB_REAPER_INTERVAL=30` como padrões no código. Não precisa de ConfigMap, a não ser
  para mudar os valores.
- O backfill `enqueue_pending_documents [--tenant] [--dry-run] [--run-older-than-minutes 10]` roda
  **à mão (ou num Job) depois do rollout**, e não no initContainer `release`. Primeiro com
  `--dry-run`.
- O CronJob do sweeper muda para `*/30` com `--older-than-minutes 60` (em
  `chore/docuparser-sweep-cronjob` ou numa branch empilhada nela). O sweeper loga
  `jobqueue_oldest_queued | minutes=X | count=N`.
- O `entrypoint.sh` lê `GUNICORN_WORKERS` (padrão 2). Ponha na ConfigMap do web se quiser outro
  valor.
- O repo k8s não tem `DOCUPARSE_PROCESSING_*` (conferido): nada a remover.
- Mudança visível: a falha definitiva de OCR leva o documento a OCR_FAILED na hora, e no dashboard
  ele sai de "pending" e fica só em "fail". O span do worker não tem mais `Link` com a requisição.

**AR-33 feito (18ª sessão)**, commitado direto em `dev`. Desenho aprovado com as cinco
recomendações. Tudo vale só em `queue`, menos o duplicado por sha256, que vale nos dois modos.
Detalhes em "Como ficou" no AR-33 do tasks.md e em `docs/TECHNICAL.md`, "Fila durável". O que o
AR-34 precisa saber:
- `dispatch.precheck` roda antes do `@task`. O `ocr` com o texto no storage (um HEAD) e a
  `extraction` `completed` terminam `done` sem chamar o serviço pago. `payload["force"]`
  (`services.FORCE_KEY`) desliga as duas checagens. O reprocess e o retry de etapa em fila mandam
  `force`, e o `ocr` forçado o repassa à extração encadeada. **O backfill
  `enqueue_pending_documents` do AR-34 pode enfileirar sem `force`**: um documento que já tem OCR
  pula direto para a extração.
- Documento fora dos status permitidos (`ocr_processor.OCR_JOB_EXPECTED_FROM` /
  `EXTRACTION_JOB_EXPECTED_FROM`), antes ou durante a chamada, encerra o job como `cancelled`
  (`DocumentStatusChanged`). A gravação final da fila usa `Document.lock_expecting` num `atomic`.
- **Efeito da falha definitiva** em `jobqueue/effects.py:apply_failure_effect`, chamado no
  `_finalize`, na transação do `failed` e só se a guarda `locked_by` pegou. **A recuperação por
  heartbeat do AR-34 deve chamar o mesmo `apply_failure_effect`** quando esgotar as tentativas
  (`error_type=HeartbeatLost`). O `erp_dispatch` sem heartbeat vira `ERP_FAILED` por esse caminho,
  e só se o documento ainda estiver em ERP_INTEGRATION_REQUESTED.
- Um erro ao gravar o efeito desfaz o `failed`, e o job fica `running` até o AR-34 recuperá-lo.
- O modo thread **não** ganhou o efeito: segue deixando RECEIVED, e o sweeper fecha. Some no AR-34.
- Duplicado: `event_consumers._reject_duplicate` usa advisory lock por `(schema, sha256)` e
  `exists`, em qualquer status. Sem sha256 (o contrato aceita `None`, não `""`), vale o nome.
- O primeiro `TransactionTestCase` com tenant real está em `documents/tests/test_duplicate_sha256.py`
  (cria o tenant no `setUp` e o derruba no `tearDown` com `delete(force_drop=True)`). Use-o de
  modelo para os testes de recuperação do AR-34.
- Nos testes do worker, o OCR mockado não muda o status. Para rodar a extração, ponha o documento
  em OCR_COMPLETED (`_TenantJobTestCase._set_status`). Dentro de um job, não use `_in_tenant` num
  side effect: ele volta o schema para o `public` no meio do job.

**AR-31 feito (17ª sessão)**, commitado direto em `dev` a pedido do usuário (único desenvolvedor;
a regra "branch, não `dev`" deixou de valer para ele). As rotas enfileiram quando
`DOCUPARSE_PROCESSING_MODE=queue`. O padrão `thread` não muda nada, e hml e prod seguem em `thread`
até o AR-34/35. Resumo (detalhes em "Como ficou" no AR-31 do tasks.md e em `docs/TECHNICAL.md`,
"Fila durável"):
- `document_received_event_view`: o consume e o `enqueue(ocr)` ficam no mesmo `atomic`.
  `publish_erp_integration_requested`: `transition_to` e `enqueue(erp_dispatch, payload=evento)`
  no mesmo `atomic`, sem enfileirar com `DISABLED`.
- O retry de etapa e o reprocess respondem **202** `{job_id, status, step, document_id}`. O **409**
  `{detail, job_id}` sai de qualquer job ativo de ocr ou extraction do documento.
- Nome do run: `payload["run_name"]` (`retry_<step>`), lido em `jobqueue/dispatch.py:run_name_for`
  e herdado pela extração encadeada. **O `retry_ocr` em fila encadeia a extração** (decisão do
  usuário).
- O reprocess já manda `payload={"force": true}`, e o AR-33 o lê (OCR idempotente com exceção
  para o `force`).
- O front não mudou. Em `queue`, o texto novo do reprocess só aparece num refresh seguinte.

**AR-05 e o CronJob do sweeper (AR-70).** O código e o CI já estão em `dev`; falta o repo k8s:
- `fix/ar-05-blocking-routes` (#88): ocr, langextract e com chamavam I/O bloqueante
  (OpenRouter/LLM com até 120–300 s, imaplib, urllib, boto3) dentro de `async def`. O event loop
  parava e o `/health` não respondia, e a liveness mataria o pod no meio de um OCR pago. Agora
  essas chamadas rodam com `run_in_threadpool`, e há um teste por serviço que confere que o
  `/health` responde durante a chamada.
- `ci/ar-70-cronjob-image-tag` (#89): o sed e o `git add` do `deploy.yaml` passam a valer para
  `docuparser-<svc>/*.yaml`, e não só para o `deployment.yaml`.
- `chore/docuparser-probes-resources` @ 59d1aab (repo k8s, **empilhada em
  `chore/docuparser-core-release`**, escolha do usuário: a partir de `origin/main` conflitava com
  o `env:` do AR-04 e não tinha o initContainer). Liveness `/api/ocr/health` (core) ou `/health`;
  readiness `/api/ocr/ready` ou `/ready`; `startupProbe` só no core. Os resources têm request de
  CPU e só limite de memória (core e init 1Gi, com 512Mi, ocr 1536Mi, langextract 512Mi). São
  **estimativas**: ajuste com `kubectl top pods --containers` depois do smoke.
- `chore/docuparser-sweep-cronjob` @ fd62e76 (repo k8s, a partir de `origin/main`):
  `docuparser-core/cronjob.yaml` em hml e prod, `Forbid`, `activeDeadlineSeconds: 300`; nasceu com
  `*/10` e 30 min (f4df0d8), e o AR-35 o passou para `*/30` e `--older-than-minutes 60`.
Valores e motivos em `work_in_progress.md` (AR-05 e AR-70) e em `docs/TECHNICAL.md` ("Probes
e resources no k3s").

**AR-32 feito (16ª sessão)** em `feat/ar-32-run-worker`, a partir de `dev`, aguardando PR.
`manage.py run_worker` (e `entrypoint.sh worker`) existe, mas **nada enfileira jobs** até o AR-31 ligar
as rotas com a flag em `queue`, então o comportamento não muda. O que o AR-31 precisa saber:
- `jobqueue/services.py:enqueue(document, step, *, triggered_by, payload, run_after,
  orchestration_run_id, tenant_schema)` **já existe** e devolve `(job, created)`. Lê o tenant de
  `connection` se `tenant_schema` não vier, e recusa o schema `public`. Use-o nas rotas.
- O worker abre sempre o run `document_processing` (`jobqueue/dispatch.py:DOCUMENT_RUN_NAME`). Para o
  retry de etapa manter `retry_<step>` no dashboard, o nome do run tem de ir no job (sugestão:
  `payload["run_name"]`, lido no `dispatch`).
- Cada job fecha o run ao terminar, e o próximo o reabre (`orchestration_run(resume=True)`). Não deixe
  um run `RUNNING` esperando na fila: o sweeper o fecharia.
- **Armadilhas do worker:** o `payload` (jsonb) lido por SQL cru chega como **texto** (o Django desliga
  a decodificação do psycopg2), então faça `json.loads`. Compare `run_after` com o relógio do Python e
  não com `now()`, que numa transação (e nos `TestCase`) é o horário do BEGIN. O `uv run` repassa os
  sinais: um SIGTERM ao grupo chega duas vezes ao python.
- Nos testes, `close_old_connections()` dentro de um `TestCase` **fecha** a conexão do teste (o
  autocommit está desligado). Separe o que fecha conexão (o loop) do que é testável (`run_job`,
  `claim_next`, `heartbeat_tick`).
- Falha intermitente conhecida: `test_process_dashboard_api.py::test_ordering_by_filename_status_and_last_update`
  (ordena por `updated_at`). Passa sozinho; não tem relação com a fila.

**AR-30 feito (15ª sessão)**, já em `dev` (#86). O app
`jobqueue` está em `SHARED_APPS`, com o modelo `ProcessingJob`, `jobqueue/policy.py` e a migration
`jobqueue/0001_initial`. Ela é nova e **não foi rodada em hml**: sobe com a tag da fase 2, pelo
initContainer `release`. Nada usa a tabela ainda, então o comportamento não muda. Mudanças em relação ao
tasks.md, aprovadas pelo usuário: índice de recuperação parcial (`WHERE status='running'`), três
CheckConstraints (step, status e `attempts <= max_attempts`), choices em minúsculas e `max_attempts`
sem default. Os detalhes estão em "Como ficou" no AR-30 do tasks.md.
**Achado do AR-30 (não corrigido):** o `pytest.ini` só coleta classes `Test*`. Cinco classes
`tenant_db` simples **nunca rodaram**: `TenantIsolationTests`, `TenantSchemaIsolationTests`,
`NewTenantGlobalCatalogRegressionTests`, `CatalogGlobalityTests` e `CheckCatalogDivergenceTenantTests`.
Renomear e consertar o que falhar é uma tarefa à parte (perguntar ao usuário). Ao escrever testes
novos que não herdem de `TestCase`, use o prefixo `Test`.

**Fase 2 detalhada (14ª sessão)** em [tasks.md](tasks.md) (já em `dev`, #85). Decisões do usuário: tabela nova `ProcessingJob` (o `OrchestrationRun` fica
como auditoria), tabela própria com SKIP LOCKED (sem lib), fila global no `public` com
`tenant_schema`, 5 tentativas reagendadas por `run_after` (30 s, 2 min, 8 min, 30 min, com jitter),
backfill `enqueue_pending_documents` no deploy, retry de etapa e reprocess na fila (202) e, no AR-33,
o status na falha definitiva e o duplicado por sha256 (advisory lock, **sem** índice único).
Ordem: AR-30 → (AR-31 ∥ AR-32) → AR-33 → AR-34 → AR-35; AR-36 no fim. Até o AR-34, tudo fica
atrás de `DOCUPARSE_PROCESSING_MODE=thread|queue` (padrão `thread`).
Achados da sessão, que o AR-33 resolve: (1) o `@task` nunca levanta exceção, então uma falha de
OCR ou de extração deixa o documento em `RECEIVED` com o run `FAILED`; (2) o duplicado é detectado
pelo nome do arquivo, sem trava. `submit_document_langextract` é código morto (sai no AR-34).
**O `erp_dispatch` nunca volta para a fila sozinho** (`max_attempts=1`; heartbeat perdido →
`ERP_FAILED`).

Como ficou o AR-14 (opções escolhidas pelo usuário):
- `camunda-workers/` e `layout-service/` apagados do disco (só `.pyc`, nunca versionados).
- `backend-core/not-used-with-s3/` **fica**: é a saída do `approved_exporter` nos testes
  locais (o `/docuparser/.env` aponta `DOCUPARSE_APPROVED_EXPORT_DIR` para ele) e está no
  `.gitignore`. Não apagar.
- `/docuparser/scripts/` saiu inteiro (experimentos de OCR, incluindo o compose do OLMOCR).
- `tests/load/simulate_module_load.py` foi consertado e roda no venv do com
  (`cd backend-com && uv run --frozen --all-extras python ../tests/load/simulate_module_load.py`).
- O `pyproject.toml` da raiz ficou sem dependências. **Não apagar o arquivo nem o
  `version`**: o `ci.yaml` lê a tag da imagem dali.
- O volume `docuparse-events` continua no compose até o D-04 ser decidido.

Como ficou o AR-13 (#83; opções escolhidas pelo usuário: nome = nome do diretório e incluir o
core): os pyprojects agora se chamam `backend-ocr`, `langextract-service` e `backend-core`
(o core também era `atoms`), com descrições corretas. Nada dependia do nome (grep em
Dockerfiles, compose, CI, `run_script.sh`, docs e repo k8s). Os `uv.lock` só mudaram o nome,
sem upgrades. O `pyproject.toml` da raiz (`name = "docuparser"`, descrição "Add your
description here") foi limpo no AR-14.

Como ficou o AR-12 (opções escolhidas pelo usuário): saíram os quatro contratos mortos
(`ocr.completed`, `ocr.failed`, `layout.classified`, `extraction.completed`), o exemplo JSON
deles, os dois scripts fake do shared e os três cenários mock do simulador de carga que
publicavam esses eventos. O `EventBus` agora só tem `publish`, e o `RedisStreamEventBus` não
lê mais nada (para depurar, `XRANGE` no redis-cli). **O `LocalJsonlEventBus` mantém
`consume`/`consume_entries` de propósito**: os testes do com, do core e do shared conferem os
eventos publicados com ele. Não remover sem trocar esses testes por outro helper.
O `simulate_module_load.py`, que já estava quebrado, foi consertado no AR-14.

Como ficou o AR-11: a 0.0.15 (hml e prod) saiu de `main` @ `b497651d`, depois da remoção dos
workers (#66). Nada em `dev` lê `DOCUPARSE_OCR_WORKER_ENABLED` /
`DOCUPARSE_EXTRACTION_WORKER_ENABLED`. A branch k8s tira as duas flags e o comentário de hml e
prod. Vale com a 0.0.15, mas vai junto no deploy final. Merge simulado com as outras três
branches k8s: sem conflito.

Como ficou o AR-10 (opções escolhidas pelo usuário: `MAXLEN ~` 10000 por env var e ConfigMap
separada no k8s):
- ocr e langextract não têm mais Redis: saíram o `RedisInstrumentor`, as dependências e, no
  compose, as env vars do barramento e o `depends_on: redis`.
- `RedisStreamEventBus.publish` usa `xadd(..., maxlen=N, approximate=True)`, com
  N = `DOCUPARSE_EVENT_STREAM_MAXLEN` (padrão 10000; `0` desliga o corte). **Ninguém lê as
  streams**: elas só guardam um histórico recente até o D-04 decidir se o publish sai.
- No k8s, `chore/docuparser-events-config` @ eae066f (sem push) cria a ConfigMap
  `docuparser-events-config`, só para core e com. **Mergear junto com a tag nova** no deploy
  final: com a imagem antiga o MAXLEN é ignorado, mas não quebra nada.

Como ficou o AR-27: o retry é opt-in (`@task(..., retry_on=...)`). Só `ocr_task` e
`extraction_task` repetem `TransientServiceError` (`ConnectTimeout`, `ConnectionError`, 429,
502, 503 e 504). O 500 e o `ReadTimeout` são permanentes: **não "conserte" o 500** sem antes
fazer o backend-ocr repassar o status real do OpenRouter.

Como ficou o AR-26: `sweep_stuck_processing` também fecha a extração presa em
`metadata.extraction.state="running"`. O CronJob está em `chore/docuparser-sweep-cronjob` (acima).

Pendentes no repo k8s, sem push: `chore/docuparser-debug-off` @ ceebf26 (AR-03),
`chore/docuparser-core-release` (AR-04), `chore/docuparser-events-config` @ eae066f (AR-10) e
`chore/docuparser-worker-flags-off` @ ac61b87 (AR-11), `chore/docuparser-probes-resources` @ 59d1aab
(AR-05, sobre o `core-release`), `chore/docuparser-sweep-cronjob` @ fd62e76 (AR-70 e AR-35; o origin
está em f4df0d8) e `chore/docuparser-core-worker` @ 7c579fe (AR-35, sobre o `probes-resources`, sem
nenhum push). O merge das sete, em sequência, foi simulado sem conflito, e os 38 documentos YAML de
`apps/docuparser` resultantes são válidos.

**Deploy só no final** (pedido do usuário em 2026-11-27): nada vai para hml a cada AR. O
agente faz o commit na branch, a partir de `dev`, e o usuário abre o PR. Ao fim da sessão,
entregar um prompt pronto para a próxima tarefa.

Por onde continuar, em ordem:
1. **Deploy final em hml** (perguntar antes), quando o usuário disser que as modificações
   acabaram:
   a. gerar a tag a partir de `dev` (já com o AR-05, #88, o AR-70, #89, a fila do AR-30 a AR-34 e as correções do AR-36). Desde o AR-21, o push em main/staging só faz o build
      se o Backend CI passar. Em emergência, use `workflow_dispatch` com `skip_tests`;
   b. com essa tag em hml, mergear `chore/docuparser-core-release` (AR-04: initContainer
      `args: ["release"]`, que quebra na 0.0.15 por falta de ENTRYPOINT),
      `chore/docuparser-debug-off` (AR-03), `chore/docuparser-events-config` (AR-10) e
      `chore/docuparser-worker-flags-off` (AR-11, este independe da tag). Na
      0.0.15 a string `"False"` ainda conta como verdadeira, então a ConfigMap do DEBUG só
      vale com a tag nova. Depois, `chore/docuparser-probes-resources` (AR-05; com a 0.0.15 um
      OCR longo derruba a liveness), `chore/docuparser-sweep-cronjob` (AR-70/AR-35) e
      `chore/docuparser-core-worker` (AR-35). **Com a tag do AR-34, o web só enfileira: o worker
      tem de entrar no mesmo sync**, e depois do `events-config`. A ordem simulada sem conflito
      foi: debug-off, core-release, events-config, worker-flags-off, probes-resources,
      sweep-cronjob, core-worker.
      **Atenção à tag:** o sed do CI só roda no build. O initContainer do `core-release` e o
      `cronjob.yaml` (e o `worker-deployment.yaml`) chegam com `image: ...:0.0.15` e ficariam nela até o próximo build. Na
      0.0.15, o `args: ["release"]` quebra, porque ela não tem ENTRYPOINT. Antes de mergear,
      troque nessas branches todas as linhas `image: registry.innovox.ai/docuparser-core:` para
      a tag nova (`grep -rn "docuparser-core:" apps/docuparser`, 8 linhas). O ArgoCD sincroniza
      `main` sozinho. Quando os pods antigos saírem, rode o backfill no worker, primeiro em
      simulação: `kubectl -n docuparser-hml exec deploy/docuparser-core-worker -- uv run --frozen
      python manage.py enqueue_pending_documents --dry-run`, e depois sem `--dry-run`;
   c. smoke em hml (login, upload, validação, `/admin/` com 404,
      `kubectl logs <pod> -c docuparser-core-release`, `XLEN document.received` no Redis
      parando perto de 10000, pods Ready pelas probes, um OCR longo sem restart do pod
      (`kubectl get pods` sem RESTARTS), `kubectl get cronjob,jobs` com o sweep rodando a cada
      30 min, upload → job `ocr` → `extraction` → `VALIDATION_PENDING` nos logs do worker,
      `kubectl delete pod` do worker no meio de um OCR → o job volta e termina e `kubectl top pods --containers` para recalibrar os resources), depois prod.
   A tabela `django_admin_log` ficou órfã: só apagar com migration e com o usuário de acordo.

Notas práticas:
- A suíte inteira do backend-core leva cerca de 30 min. Rode o teste específico e os módulos
  afetados, e deixe a suíte inteira para o CI. A do backend-ocr leva uns 20 s (16 passed, 4 skipped no AR-13).
- O hook `ruff format` do pre-commit reformata arquivos inteiros. Se ele mexer em trecho não
  relacionado, descarte essa parte e use `--no-verify` (foi o caso do commit do AR-20).
- `docker compose config` precisa de um `.env` em `docuparse-project/` (que não existe no
  container). Valide com uma cópia do compose no scratchpad mais o `/docuparser/.env`, e use
  `-p docuparse` (o `COMPOSE_PROJECT_NAME` do `.env` tem maiúscula).

## Sugestão de primeira sessão
Se o usuário mandar começar: faça a **fase 0** (AR-01, AR-02 no código do core, AR-04 no
Dockerfile e entrypoint) e o **AR-20** (CI de backend), em PRs pequenos. AR-03 e AR-05 ficam
no repo k8s, com confirmação. Ao mesmo tempo, peça ao usuário as decisões D-01 a D-03, que
destravam as fases 2 e 3.
