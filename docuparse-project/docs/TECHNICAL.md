# Documentação Técnica — DocuParse

## Índice

1. [Visão Geral da Arquitetura](#visão-geral-da-arquitetura)
2. [Como Executar Localmente](#como-executar-localmente)
3. [Estrutura do Projeto](#estrutura-do-projeto)
4. [Front-end](#front-end)
5. [Back-end Core](#back-end-core-backend-core)
6. [Serviço de Captura de Documentos](#serviço-de-captura-backend-com)
7. [Serviço de OCR](#serviço-de-ocr-backend-ocr)
8. [Extração de campos com LLM](#extração-de-campos-com-llm-backend-ocr-apiv1extract)
9. [Banco de Dados](#banco-de-dados)
10. [Estrutura do Banco de Dados](#estrutura-do-banco-de-dados)
11. [Eventos e Mensageria](#eventos-e-mensageria)
12. [Observabilidade e Rastreamento Distribuído](#observabilidade-e-rastreamento-distribuído)
13. [Autenticação e Permissões](#autenticação-e-permissões)
14. [Variáveis de Ambiente](#variáveis-de-ambiente)
15. [Probes e resources no k3s](#probes-e-resources-no-k3s)

---

## Visão Geral da Arquitetura

O DocuParse é um sistema de processamento de documentos baseado em microsserviços. Cada serviço tem uma responsabilidade bem definida; o processamento de documentos usa chamadas HTTP do backend-core para o OCR e a extração.

| Componente | Tecnologia | Porta | Responsabilidade |
|---|---|---|---|
| Front-end | React + Vite | 5173 | Interface do usuário |
| backend-core | Django + DRF | 8000 | Orquestração, API principal, autenticação |
| backend-com | FastAPI | 8070 | Captura de documentos (upload, email, WhatsApp) |
| backend-ocr | FastAPI | 8080 | OCR (extração de texto) e extração de campos com LLM (`/api/v1/extract`) |
| PostgreSQL | postgres:16 | 5432 | Banco de dados relacional |
| Redis | redis:7 | 6380 | Barramento de eventos + cache |
| MinIO | minio | 9000/9001 | Object storage (arquivos e textos) |
| OTel Collector | otel-collector-contrib | 4317 (gRPC) / 4318 (HTTP) | Coleta OTLP, redação básica, tail sampling |
| Jaeger | jaeger all-in-one | 16686 (UI) | Armazenamento e visualização de traces |

### Fluxo Principal

```
[Usuário / E-mail / WhatsApp]
         |
         v
   backend-com (captura)
         | HTTP POST: document.received
         v
   backend-core (registra documento e enfileira o job `ocr`)
         | fila durável (Postgres) → backend-core-worker
         v
   backend-ocr (OCR — extração de texto)
         | auto_extract_after_ocr()
         v
   backend-ocr /api/v1/extract (extração de campos com LLM)
         |
         v
   ExtractionResult salvo → status VALIDATION_PENDING
         |
         v
   [Operador valida / aprova / rejeita no front-end]
```

---

## Como Executar Localmente

### Pré-requisitos

- Docker e Docker Compose instalados
- Arquivo `.env` configurado na raiz de `docuparse-project/` (ver seção [Variáveis de Ambiente](#variáveis-de-ambiente))

### Subir todos os serviços

```bash
cd docuparse-project/
docker compose up --build
```

A imagem do `backend-core` tem dois modos (`backend-core/entrypoint.sh`):

- **`release`**: `migrate_schemas --shared`, `migrate_schemas` (tenants) e `seed_data`,
  e sai. Roda uma vez por deploy. No compose, é o serviço `backend-core-release`, e o
  `backend-core` só sobe depois que ele termina com sucesso.
- **`web`** (padrão): `gunicorn core.wsgi` com **1 worker** e threads. Um worker só,
  de propósito: o processamento roda num `ThreadPoolExecutor` em memória, e cada worker
  criaria o próprio pool. Isso vale até existir a fila durável.

| Variável | Padrão | Descrição |
|---|---|---|
| `DOCUPARSE_MIGRATE_ON_BOOT` | `true` | Se `true`, o modo `web` roda o `release` antes de subir (compatível com o CMD antigo). O compose usa `false`. No k8s, passar para `false` quando o release virar initContainer ou Job |
| `GUNICORN_THREADS` | `4` | Threads do worker do gunicorn |
| `GUNICORN_TIMEOUT` | `120` | Timeout de requisição do gunicorn, em segundos |
| `GUNICORN_CMD_ARGS` | — | Flags extras lidas pelo próprio gunicorn. O compose usa `--reload` |

O `/admin/` do Django perde o CSS sem o `runserver`: não há `STATIC_ROOT` nem whitenoise.

### Conta admin padrão

| Campo | Valor padrão |
|---|---|
| E-mail | `admin@docuparse.com` |
| Senha | `admin123` |

Para sobrescrever na produção, defina no `.env`:
```
DOCUPARSE_ADMIN_EMAIL=seu@email.com
DOCUPARSE_ADMIN_PASSWORD=suasenha
```

### Acesso à interface

Após o startup: `http://localhost:5173`

### Comandos úteis

```bash
# Ver logs de um serviço específico
docker compose logs -f backend-core

# Executar comando Django dentro do container
docker compose exec backend-core python manage.py shell

# Acessar o banco de dados diretamente
docker compose exec postgres psql -U docuparse -d docuparse
```

---

## Estrutura do Projeto

```
docuparse-project/
├── frontend/                  # React SPA (Vite)
│   └── src/
│       ├── main.jsx           # Aplicação completa (SPA)
│       └── models/            # Schemas de extração por tipo de documento
│           ├── boleto/
│           ├── contadeagua/
│           ├── nota_fiscal/
│           └── recibo/
│
├── backend-core/              # Django — API principal
│   ├── core/
│   │   ├── settings.py        # Configurações Django
│   │   └── urls.py            # Roteamento principal
│   ├── documents/             # App de documentos
│   │   ├── models.py          # Modelos do banco
│   │   ├── views.py           # Endpoints da API
│   │   ├── services/          # Lógica de negócio
│   │   │   ├── ocr_processor.py       # Processamento OCR + extração automática
│   │   │   ├── ocr_client.py          # Client HTTP para backend-ocr
│   │   │   └── langextract_client.py  # Client HTTP da extração (backend-ocr /api/v1/extract)
│   │   └── management/commands/
│   │       └── sweep_stuck_documents.py
│   ├── users/                 # App de usuários
│   │   ├── models.py          # Permission, Role
│   │   ├── auth_views.py      # Login, logout, refresh
│   │   ├── user_views.py      # CRUD de usuários
│   │   └── management/commands/
│   │       ├── seed_permissions.py
│   │       └── seed_admin.py
│   └── models/                # Heurísticas de classificação de texto
│       ├── nota_fiscal/schemas.py
│       ├── boleto/schemas.py
│       └── contadeagua/schemas.py
│
├── backend-com/               # FastAPI — captura de documentos
│   └── src/backend_com/
│       ├── api/app.py         # Rotas FastAPI
│       ├── config.py          # Configurações
│       └── atoms/             # Módulos funcionais (email, whatsapp, upload)
│
├── backend-ocr/               # FastAPI — OCR
│   └── api/app.py             # /api/v1/process (OCR) e /api/v1/extract (LLM, AR-50)
│
│   └── api/app.py             # Endpoint /api/v1/classify-layout
│
├── contracts/                 # Schemas de eventos compartilhados
│   └── events/schemas.py      # Pydantic: DocumentReceivedEvent, ERP*Event, etc.
│
├── shared/                    # Utilitários compartilhados
│   ├── docuparse_storage/     # Abstração de storage local
│   ├── docuparse_events/      # Abstração do barramento de eventos
│   └── docuparse_observability/ # Logging estruturado
│
├── docker-compose.yml         # Orquestração completa
├── .env                       # Variáveis de ambiente
└── scripts/
    └── backup_local_data.sh   # Backup dos volumes Docker
```

---

## Front-end

### Tecnologia

| Item | Valor |
|---|---|
| Framework | React 18.2.0 |
| Build tool | Vite 5.0.8 |
| Linguagem | JavaScript (JSX) |
| Estilos | Tailwind CSS 3.4.1 |

### Principais Bibliotecas

| Biblioteca | Finalidade |
|---|---|
| `axios` | Consumo de APIs HTTP |
| `lucide-react` | Ícones SVG |
| `tailwindcss` | Utilitários CSS |
| `tailwind-merge` | Merge de classes Tailwind |
| `clsx` | Composição de class names |

### Configuração (`vite.config.js`)

```js
// Proxy em desenvolvimento:
/api  →  http://127.0.0.1:8000   (backend-core)
/com  →  http://127.0.0.1:8070   (backend-com)
```

### Onde está configurada

- `frontend/package.json` — dependências
- `frontend/vite.config.js` — build e proxy
- `frontend/src/main.jsx` — aplicação completa (SPA de arquivo único)

### Modelos de Extração (frontend)

Os modelos definem os campos esperados por tipo de documento e são usados na tela de extração manual:

| Pasta | Tipo de documento |
|---|---|
| `src/models/boleto/` | Boleto bancário |
| `src/models/contadeagua/` | Conta de água |
| `src/models/nota_fiscal/` | Nota fiscal eletrônica |
| `src/models/recibo/` | Recibo de serviço |

### Navegação (NAV_ITEMS)

| ID | Label | Permissão necessária |
|---|---|---|
| upload | Upload | `documents.send` |
| inbox | Inbox | `inbox.view` |
| dashboard | Dashboard | `inbox.view` |
| validation | Validacao | `documents.validate` |
| settings | Configuracoes | `roles.manage` |
| users | Usuários | `users.manage` |
| roles | Roles | `roles.manage` |

---

## Back-end Core (`backend-core`)

### Tecnologia

| Item | Valor |
|---|---|
| Framework | Django 5.0.1 |
| API | Django REST Framework 3.14.0 |
| Autenticação | djangorestframework-simplejwt 5.3.1 |
| ORM | Django ORM |
| Banco | PostgreSQL (psycopg2-binary) |
| Cache/Eventos | Redis 7.4.0 |

### Arquitetura

O backend-core é organizado em dois apps Django:

- **`documents`** — documentos, configurações de schema/layout, extração, validação, ERP
- **`users`** — usuários, roles, permissões, autenticação JWT

### Endpoints da API

#### Documentos

| Método | Endpoint | Descrição |
|---|---|---|
| `GET` | `/api/ocr/documents` | Listar documentos |
| `GET` | `/api/ocr/documents/<uuid>` | Detalhe do documento |
| `DELETE` | `/api/ocr/documents/<uuid>/delete` | Excluir documento |
| `GET` | `/api/ocr/documents/<uuid>/file` | Download do arquivo original |
| `POST` | `/api/ocr/documents/<uuid>/reprocess-ocr` | Reprocessar OCR |
| `POST` | `/api/ocr/documents/<uuid>/langextract` | Disparar extração manualmente |
| `POST` | `/api/ocr/documents/<uuid>/validate` | Validar / aprovar / rejeitar |
| `GET` | `/api/ocr/documents/<uuid>/erp` | Estado do lançamento da despesa no ERP, resumo do que será enviado e pendências |
| `POST` | `/api/ocr/documents/<uuid>/erp/confirm` | O analista confirma o envio ao ERP (permissão `erp.send`) |
| `POST` | `/api/ocr/documents/<uuid>/erp/retry` | Reenvio de uma falha retentável, com espera crescente (permissão `erp.send`) |
| `POST` | `/api/ocr/classify-text` | Classificar texto (heurística) |

#### Configurações

| Método | Endpoint | Descrição |
|---|---|---|
| `GET/PATCH` | `/api/ocr/settings/integrations` | Configurações de integração |
| `GET/PATCH` | `/api/ocr/settings/ocr` | Configurações de OCR |
| `GET/PATCH` | `/api/ocr/settings/email` | Configurações de e-mail |
| `GET/POST` | `/api/ocr/schema-configs` | Schemas de extração |
| `GET/PATCH` | `/api/ocr/schema-configs/<uuid>` | Detalhe do schema |
| `GET/POST` | `/api/ocr/layout-configs` | Configurações de layout |

#### Operações

| Método | Endpoint | Descrição |
|---|---|---|
| `GET` | `/api/ocr/engines` | Engines de OCR disponíveis |

#### Autenticação

| Método | Endpoint | Descrição |
|---|---|---|
| `POST` | `/api/auth/login` | Login (e-mail + senha) |
| `POST` | `/api/auth/logout` | Logout (blacklist token) |
| `POST` | `/api/auth/refresh` | Renovar access token |
| `POST` | `/api/auth/register` | Registrar usuário |
| `GET` | `/api/auth/me` | Dados do usuário logado |

#### Usuários / Roles

| Método | Endpoint | Descrição |
|---|---|---|
| `GET` | `/api/auth/permissions` | Listar permissões |
| `GET/POST` | `/api/auth/roles` | Listar / criar roles |
| `GET/PATCH/DELETE` | `/api/auth/roles/<uuid>` | Detalhe da role |
| `GET/POST` | `/api/auth/users` | Listar / criar usuários |
| `GET/PATCH` | `/api/auth/users/<id>` | Detalhe do usuário |

#### Saúde

| Método | Endpoint | Descrição |
|---|---|---|
| `GET` | `/api/ocr/health` | Health check |
| `GET` | `/api/ocr/ready` | Readiness check |

### Management Commands

```bash
python manage.py migrate              # Aplicar migrations
python manage.py seed_permissions     # Criar permissões padrão
python manage.py seed_admin           # Criar usuário admin
python manage.py erp_live_writes --tenant <slug> --enable --confirm <slug>  # Habilitar o envio real ao Superlógica (por tenant)
python manage.py import_legacy_sqlite # Importar dados legados
python manage.py sweep_stuck_documents [--older-than-minutes 30] [--tenant <slug>] [--dry-run]
                                      # Marca como falhos documentos e extrações parados fora da fila
python manage.py run_worker [--concurrency 2] [--poll-interval 2] [--steps ocr,extraction,erp_dispatch]
                                      # Worker da fila durável (ver "Fila durável" abaixo)
python manage.py enqueue_pending_documents [--tenant <slug>] [--dry-run] [--run-older-than-minutes 10]
                                      # Enfileira o que ficou fora da fila (rodar depois do rollout)
python manage.py replay_pending_ingest [--older-than-minutes 5] [--tenant <slug>] [--dry-run]
                                      # Cria os documentos cujo aviso do com ao core falhou (ver abaixo)
python manage.py tenant_command reconcile_storage --schema=tenant_<slug> [--direction ...] [--delete-orphans]
                                      # Banco ↔ storage de UM tenant (storage-to-db lista só documents/<slug>/)
```

### Processamento em segundo plano e conexão com o banco

Desde o AR-34, todo o processamento (OCR, extração e envio ao ERP) roda na fila durável,
num processo separado (`entrypoint.sh worker`, ver "Fila durável" abaixo). O processo web não
guarda estado e roda com `GUNICORN_WORKERS` processos (padrão 2). O pool em memória
(`processing_queue.py`) e a flag `DOCUPARSE_PROCESSING_MODE` saíram, e também o endpoint
`process-ocr`, que não tinha chamador. O langextract manual (`POST …/langextract`) continua
síncrono, porque o usuário espera o resultado na tela.

Regras para qualquer thread de fundo que usa o ORM (o worker as segue):

- Chamar `close_old_connections()` antes de cada unidade de trabalho e `connection.close()`
  no fim da thread. O Django só renova conexões no ciclo HTTP; sem isso, depois de um restart
  do Postgres toda tarefa falha com a conexão morta.
- Capturar as exceções com `logger.exception`.

**Varredura de documentos parados.** Um job com o worker morto é recuperado pelo reaper da fila
(ver "Fila durável"). O sweeper é a defesa para o que ficou **fora** da fila: um documento em
`RECEIVED` sem job, uma extração parada em `running` sem job ou um run do orquestrador `RUNNING`
que nenhum job ativo referencia. Documentos com job ativo (`queued`, inclusive esperando o
backoff, ou `running`) e runs de um job ativo são ignorados. O comando `sweep_stuck_documents`
corrige os três casos, num só limite de tempo:

- fecha como `FAILED` os runs `RUNNING` de qualquer etapa (`document_processing`,
  `retry_ocr`, `retry_extraction`, `document_validation`) iniciados antes do limite;
- marca como `OCR_FAILED` os documentos em `RECEIVED` sem alteração nesse período e sem run
  recente;
- marca como `failed` (`error_type=StuckInQueue`) a extração parada em `running`, em
  qualquer status (a automática roda em `OCR_COMPLETED`; a manual, em qualquer um). O status
  do documento não muda, igual a uma falha real de extração, e o retry de "extraction" no
  dashboard fica liberado.

Não mexe em `ERP_INTEGRATION_REQUESTED`: com `SuperlogicaMode.DISABLED` o documento fica
nesse status de propósito. O comando é idempotente. No início, loga
`jobqueue_oldest_queued | minutes=X | count=N`: a idade do job `queued` mais antigo já liberado
(`run_after` vencido), de todos os tenants (base do alerta do AR-73). No k3s, ele roda num CronJob a
cada 30 min, em hml e em prod (AR-70; o AR-35 passou de `*/10` com 30 min para `*/30` com 60 min,
porque o reaper do worker já recupera os jobs sem heartbeat em ~2,5 min):
`apps/docuparser/{hml,prod}/docuparser-core/cronjob.yaml`
no repo `innovox-kubernetes-deployments`. O CronJob usa `concurrencyPolicy: Forbid`,
`backoffLimit: 0`, `activeDeadlineSeconds: 300` e `--older-than-minutes 60`, com a mesma
imagem, ConfigMap e Secret do core. Os argumentos são
`["uv", "run", "--frozen", "python", "manage.py", "sweep_stuck_documents", ...]`, que passam
pelo `entrypoint.sh` (caso `*`). Um `command: ["python", ...]` não funciona: pula o entrypoint,
e o `python` do sistema não enxerga o `.venv` do uv. O `deploy.yaml` do CI troca a tag da imagem
em todos os YAMLs da pasta do serviço, então a do CronJob acompanha a do deployment.

O limite precisa ser maior que o tempo normal de um documento na fila mais o tempo de
processamento.

**Replay das pendências do com (AR-60/AR-61).** Quando o aviso do backend-com ao core termina
em `timeout` ou `failed`, o com grava `documents/{slug}/{id}/pending-core-sync.json` ao lado do
original (payload do evento, `tenant_slug`, `skip_auto_process`, último status, erro,
tentativas e horário). O comando `replay_pending_ingest`, para cada tenant ativo (ou só
`--tenant`), lista `documents/{slug}/`, pega os marcadores com mais de `--older-than-minutes`
(padrão 5, pelo `created_at` do marcador) e, no `tenant_context`:

- `Document` já existe (o core criou e a resposta se perdeu) → apaga só o marcador;
- não existe → `ingest_document_received` (`documents/services/document_received.py`, o mesmo
  corpo do handler `document-received`: documento e job de OCR na mesma transação, respeitando
  `skip_auto_process` e `DOCUPARSE_AUTO_PROCESS_OCR`) e apaga o marcador;
- duplicado → apaga o original e o marcador (mesmo efeito do 409 no upload).

Um marcador ilegível fica no storage, vai para o log como ERROR e faz o comando sair com
código 1. `--dry-run` só lista. Logs: `replay_pending_ingest_marker` por marcador,
`replay_pending_ingest` por tenant com mudança e `replay_pending_ingest_summary` no fim. No k3s,
roda no CronJob `docuparser-core-replay-pending` a cada 10 min, em hml e prod
(`apps/docuparser/{hml,prod}/docuparser-core/replay-pending-cronjob.yaml`, mesmo molde do
sweeper e com o `docuparser-events-config` do pod web).

O `reconcile_storage` (direção `storage-to-db`) olha só `documents/{slug do tenant atual}/`,
porque consulta o banco do schema atual: antes listava `documents/` inteiro, e o
`--delete-orphans` apagaria os originais dos outros tenants. Fora do schema de um tenant, essa
direção recusa rodar (use `tenant_command ... --schema=tenant_<slug>`), e um `--prefix` fora
de `documents/{slug}/` é recusado. Objeto de um documento com marcador de pendência nunca é
órfão: aparece como "aguardam replay_pending_ingest".

### Fila durável (`jobqueue`, fase 2 da revisão de arquitetura)

A fila é o único modo de processamento desde o AR-34. Sem um processo `run_worker` rodando, os
jobs ficam na fila (no compose, o serviço `backend-core-worker`; no k3s, o deployment
`docuparser-core-worker` do AR-35, ver "Worker da fila no k3s").

Rotas que enfileiram (AR-31):

| Rota | Comportamento |
|---|---|
| `POST …/events/document-received` | consome o evento e enfileira `ocr` no **mesmo** `atomic` (rollback não deixa nem documento nem job; evento repetido não duplica o job). 201 |
| aprovação / confirmação / reenvio ao ERP (`publish_erp_integration_requested`) | `transition_to` + `enqueue(step="erp_dispatch", payload=evento)` na mesma transação. Com `SuperlogicaMode.DISABLED`, não enfileira (de propósito) |
| `POST …/documents/<id>/retry/<step>` | **202** `{job_id, status, step, document_id}`, job com `payload.run_name = retry_<step>` e `payload.force = true` (AR-33); **409** `{detail, job_id}` se o documento já tiver job ativo de `ocr` ou `extraction` |
| `POST …/documents/<id>/reprocess-ocr` | `REJECTED → RECEIVED` + job `ocr` com `payload.force = true` (refaz o OCR e a extração mesmo com o resultado já gravado): **202**; **409** `{detail, job_id}` com job ativo, e a transição é desfeita |
| langextract manual | síncrono (não passa pela fila) |

O frontend não depende do corpo dessas respostas: o reprocess (`useDocumentMutations.ts`) ignora
o corpo e recarrega a lista, e o retry de etapa não tem chamador no front. O texto
novo do reprocess só aparece num refresh seguinte (não há polling).

**Duplicado** (AR-33): `consume_document_received` recusa com 409
(`DuplicateDocumentError`) um arquivo cujo `sha256` já existe no tenant, em qualquer status. O
mesmo arquivo com outro nome é duplicado, e arquivos diferentes com o mesmo nome são aceitos.
Um `pg_advisory_xact_lock(hashtext(schema || ':' || sha256))` serializa envios concorrentes até o
commit da transação externa. Não há índice único (prod pode já ter duplicados). Sem `sha256` no
evento, vale a checagem antiga por `original_filename`.

**Evento repetido em paralelo** (AR-36): o mesmo `event_id` enviado duas vezes ao mesmo tempo
(o backend-com reenvia em timeout) devolve 201 com o mesmo documento nos dois, e um job só. O
`_record_event_once` grava o `DocumentEvent` num savepoint; quem perde a corrida no índice
único relê o evento já commitado em vez de abortar a transação (antes: 500 com
`IntegrityError`).

**Testes de ponta a ponta** (AR-36): `jobqueue/tests/test_durable_pipeline.py`, com Postgres e
tenants reais, o código real do OCR, da extração e do conector do ERP, e só as fronteiras falsas
(`requests.request` para o backend-ocr (OCR e extração), sessões do Superlógica, storage local).
Cobrem: worker morto no meio do OCR e retomado pelo reaper de outro worker; evento duplo e
arquivo duplicado; 400 contra 503 com relógio congelado; `erp_dispatch` sem reenvio;
isolamento entre dois tenants com o mesmo UUID de documento; retry manual depois de `failed`.
Cerca de 35 s.

- Tabela `public.jobqueue_processingjob` (`ProcessingJob`): um job por `(tenant_schema,
  document_id, step)` ativo, com `step` em `ocr` · `extraction` · `erp_dispatch` e `status` em
  `queued` · `running` · `done` · `failed` · `cancelled`.
- `jobqueue/services.py:enqueue` faz `INSERT … ON CONFLICT DO NOTHING` sobre o índice único
  parcial e devolve o job ativo se ele já existir. Usa a transação corrente.
- `manage.py run_worker` (ou `entrypoint.sh worker [args]`) roda N threads de trabalho, uma de
  heartbeat e uma do reaper:
  - **claim**: `UPDATE … WHERE id = (SELECT … FOR UPDATE SKIP LOCKED LIMIT 1)` por
    `run_after, id`. Dois workers nunca pegam o mesmo job;
  - **execução**: troca para o tenant de `tenant_schema` e chama `ocr_job_task`,
    `extraction_job_task` (as tasks de hoje com `max_attempts=1`) ou
    `consume_erp_integration_requested`. O OCR e a extração rodam no run
    `document_processing` do documento (ou no nome em `payload.run_name`, como `retry_ocr`),
    retomado pelo `orchestration_run_id` do job: cada job fecha o run ao terminar, e a
    tentativa seguinte (ou a extração) o reabre. A extração encadeada herda o `run_name`;
  - **idempotência** (AR-33, `jobqueue/dispatch.py:precheck`, antes do `@task` e sem
    `TaskExecution`): o `ocr` com `raw_text_uri` cujo objeto existe no storage (um HEAD no S3;
    erro conta como ausente) não chama o backend-ocr, só leva RECEIVED/OCR_FAILED a
    OCR_COMPLETED e encadeia a extração. A `extraction` com `metadata.extraction.state ==
    "completed"` termina sem chamar o LLM. `payload.force` desliga as duas checagens, e o `ocr`
    com `force` o repassa à extração encadeada;
  - **trava de status**: o `ocr` só roda e grava com o documento em RECEIVED, OCR_FAILED,
    OCR_COMPLETED ou VALIDATION_PENDING; a `extraction`, em OCR_COMPLETED ou
    VALIDATION_PENDING. A gravação final é feita sob `select_for_update`
    (`Document.lock_expecting`). Se o status mudou (aprovação ou rejeição no meio da chamada
    paga), nada é gravado e o job termina `cancelled` (`last_error_type =
    DocumentStatusChanged`), sem encadear. Na extração, o metadata fica com `state =
    "cancelled"`. O langextract manual (síncrono) não trava;
  - **resultado**: sucesso → `done` (o `ocr` enfileira a `extraction` na mesma transação);
    erro transitório (`TransientServiceError`, ou erro fora da task) com tentativas sobrando →
    `queued` com espera de 30 s, 2 min, 8 min e 30 min (±20%); permanente ou esgotado →
    `failed`. `erp_dispatch` tem uma tentativa só;
  - **efeito da falha definitiva** (AR-33, `jobqueue/effects.py`), na mesma transação do
    `failed`: `ocr` → OCR_FAILED (se estava em RECEIVED/OCR_FAILED) com o motivo em
    `metadata.processing_error` (`error_type`, `error`, `job_id`, `attempts`); `extraction` →
    `metadata.extraction.state = "failed"`, status inalterado; `erp_dispatch` → `erp.failed`
    (ERP_FAILED e tentativa FAILED, retentável e com resultado incerto) se o documento ainda
    estiver em ERP_INTEGRATION_REQUESTED;
  - **heartbeat**: a cada 15 s, atualiza `heartbeat_at` dos jobs do processo e grava
    `/tmp/worker-alive` (liveness) se as threads de trabalho estiverem vivas. Durante a parada
    grava sem olhar as threads, que saem ao ficar ociosas (AR-38). Cada job loga
    `jobqueue_job_started` (job_id, step, document_id, tenant, attempt, locked_by) e
    `jobqueue_job_finished`;
  - **parada**: SIGTERM/SIGINT param os claims e esperam os jobs em curso até
    `DOCUPARSE_WORKER_SHUTDOWN_GRACE` (padrão 330 s; o OCR tem timeout de 300 s). O que não
    terminou fica `running` e volta pelo reaper. Um segundo sinal, mais de 2 s depois do
    primeiro, sai na hora;
  - **reaper** (AR-34, `jobqueue/reaper.py`): a cada `DOCUPARSE_JOB_REAPER_INTERVAL` s (padrão
    30), em cada worker, trata os jobs `running` de **qualquer** worker com `heartbeat_at` mais
    velho que `DOCUPARSE_JOB_LEASE_SECONDS` (padrão 120; comparado com `clock_timestamp()`). Com
    tentativas sobrando, o job volta a `queued` com o backoff da fila (o heartbeat perdido conta
    como tentativa); esgotado, vai a `failed` (`last_error_type = HeartbeatLost`) com o efeito
    da falha definitiva na mesma transação. O `erp_dispatch` **nunca** volta à fila: não se sabe
    se a Superlógica recebeu, então vira ERP_FAILED, e o reenvio é o manual. Nos dois casos, o
    run que o worker morto deixou `RUNNING` é fechado como `FAILED` (o próximo job o reabre).
    Um job por transação, com `FOR UPDATE SKIP LOCKED`: vários workers não brigam, e um erro no
    efeito desfaz só aquele job, que é tentado de novo na passada seguinte. Um worker morto é
    retomado em até lease + intervalo (~2,5 min). O lease vale para todas as etapas porque o
    heartbeat roda numa thread separada: um OCR de 300 s continua batendo a cada 15 s. Se o
    banco ficar fora por mais que o lease, um job vivo pode voltar à fila e a chamada paga
    rodar de novo; a gravação final do worker antigo é descartada pela guarda `locked_by`
    (`jobqueue_job_lock_lost`), mas o documento pode já ter sido gravado pelo `@task`. O
    fechamento do run tem a mesma guarda (AR-36, `dispatch._OwnedRunWriter`): o worker que
    perdeu o lease não regrava o run de outro worker (um COMPLETED não vira FAILED) e loga
    `jobqueue_run_close_skipped_lock_lost`;
  - **tabela ausente** (worker subindo antes da migration): loga e tenta de novo a cada 10 s.
- O `@task` continua sem levantar exceção. O worker lê `TaskResult.error.retryable`, que é
  `True` quando a exceção é de um tipo em `retry_on`.
- **Backfill** (`manage.py enqueue_pending_documents`, AR-34, `jobqueue/backfill.py`): por
  tenant, fecha os runs `RUNNING` sem job ativo e iniciados há mais de
  `--run-older-than-minutes` (padrão 10, para não fechar um langextract manual em curso),
  enfileira `ocr` para RECEIVED sem `raw_text_uri` e `extraction` para
  `metadata.extraction.state = "running"` (em OCR_COMPLETED/VALIDATION_PENDING) e para
  OCR_COMPLETED sem extração nenhuma. Uma extração que já falhou (`state = "failed"`) não volta
  sozinha. Enfileira sem `force` (a pré-checagem pula o que já está feito), com `triggered_by =
  "backfill"`. Idempotente; sai com 1 se algum tenant falhar. Roda **à mão, por `kubectl exec`
  no pod do worker, depois do rollout** (comando em "Worker da fila no k3s"), e não no
  initContainer `release` nem num Job: durante o rollout, os pods antigos ainda podem estar
  processando, e o backfill fecharia os runs deles e pagaria o OCR duas vezes.

### Worker da fila no k3s

Manifesto `apps/docuparser/{hml,prod}/docuparser-core/worker-deployment.yaml`, no repo
`innovox-kubernetes-deployments` (AR-35).

- Deployment `docuparser-core-worker`, label `app: docuparser-core-worker` (diferente do web, para
  o Service do web não mandar tráfego para ele). `replicas: 1`, `strategy: Recreate`, mesma imagem
  do core, `args: ["worker"]`. Sem Service, Ingress nem initContainer: a migration roda no
  initContainer `release` do web, e o worker espera a tabela se subir antes.
- `envFrom` igual ao do web: `docuparser-config`, `docuparser-events-config` (o `erp_dispatch`
  publica eventos) e `docuparser-secrets`. **A ConfigMap de eventos tem de existir antes**: sem
  ela, o pod fica em `CreateContainerConfigError`.
- `terminationGracePeriodSeconds: 360`, acima dos 330 s de `DOCUPARSE_WORKER_SHUTDOWN_GRACE`.
- Startup e liveness por `exec`:
  `sh -c 'test $(( $(date +%s) - $(stat -c %Y /tmp/worker-alive) )) -lt 90'`. A thread de
  heartbeat toca o arquivo a cada 15 s enquanto as threads de trabalho vivem, e também durante
  todo o drain do SIGTERM (AR-38; antes um drain acima de 90 s podia ser cortado). Startup: 10 s × 18
  (até 3 min); liveness: 30 s × 3. Sem readiness.
- Lease (120 s), intervalo do reaper (30 s) e grace (330 s) ficam nos padrões do código, sem env.
- O web tem `GUNICORN_WORKERS: "2"` no `env:` do container (não na ConfigMap compartilhada, que
  o worker, o CronJob e o release também leem).
- O `deploy.yaml` do CI troca a tag em `docuparser-core/*.yaml`, então o worker acompanha o web.
  **Com a imagem que contém o AR-34, o web só enfileira: o worker tem de subir junto.**

**Ordem do rollout da fase 2:** (1) o web sobe com a tag nova, e o initContainer cria
`jobqueue_processingjob`; (2) o worker sobe; (3) quando os pods antigos tiverem saído, rode o
backfill, primeiro em simulação:

```bash
kubectl -n docuparser-hml exec deploy/docuparser-core-worker -- \
  uv run --frozen python manage.py enqueue_pending_documents --dry-run
# conferir a saída; depois, sem --dry-run
kubectl -n docuparser-hml exec deploy/docuparser-core-worker -- \
  uv run --frozen python manage.py enqueue_pending_documents
```

Em prod, o namespace é `docuparser`. Rollback: voltar a tag do web e escalar o worker a 0
(`kubectl scale deploy/docuparser-core-worker --replicas=0`); os jobs ficam no banco, e o sweeper
marca os documentos presos.

---

## Serviço de Captura (`backend-com`)

### Tecnologia

| Item | Valor |
|---|---|
| Framework | FastAPI 0.136.0 |
| Arquitetura | Modular "Atoms" |
| Porta | 8070 |

### Endpoints

| Método | Endpoint | Descrição |
|---|---|---|
| `POST` | `/api/v1/documents/manual` | Upload manual de arquivo |
| `POST` | `/api/v1/email/webhook` | Webhook de e-mail (com validação de assinatura) |
| `POST` | `/api/v1/email/messages` | Integração IMAP |
| `POST` | `/api/v1/email/poll` | Polling IMAP manual |
| `POST` | `/api/v1/whatsapp/webhook` | Webhook Twilio/WhatsApp |
| `POST` | `/api/v1/whatsapp/poll` | Polling WhatsApp manual |
| `GET` | `/health` | Health check |

**Autenticação das rotas.** `documents/manual`, `email/poll` e `whatsapp/poll` passam por `_authenticate_caller`, que aceita o token interno (`DOCUPARSE_INTERNAL_SERVICE_TOKEN`, comparado com `hmac.compare_digest`) ou o JWT do usuário emitido pelo core (assinatura verificada com `SECRET_KEY`/`JWT_ALGORITHM`, `token_type=access`). Sem o token interno configurado, a rota só abre com `DEPLOYMENT_ENVIRONMENT` de dev (`development`, `dev`, `local`, `test`); fora disso responde **503** e o startup loga um ERROR (ambiente ausente conta como produção, porque o k8s não o define). É a mesma regra do core (AR-02) e do backend-ocr (AR-64), via `shared/docuparse_auth` (AR-94). Um token só com a forma de JWT (três segmentos) não basta: o validador antigo que aceitava isso (`_auth`, nunca ligado a uma rota) saiu no AR-63. `email/webhook` e `whatsapp/webhook` validam a própria assinatura (`X-Docuparse-Signature`, comparado com `DOCUPARSE_EMAIL_WEBHOOK_TOKEN`/`DOCUPARSE_WHATSAPP_WEBHOOK_TOKEN`). `/health` e `/ready` são abertos. **`email/messages` não tem autenticação** e nenhum código o chama (o polling IMAP processa os anexos no mesmo processo). Está registrado como AR-93 e vai ser tratado no plano próprio da ingestão por e-mail.

Após receber um documento, o `backend-com` publica um `document.received` via HTTP POST para `BACKEND_CORE_DOCUMENT_RECEIVED_URL`.

Esse aviso ao core é síncrono e vem antes do publish no barramento (AR-66). O timeout é `DOCUPARSE_CORE_SYNC_TIMEOUT_SECONDS` (padrão 15 s; antes eram 2 s fixos, AR-68). Desde o AR-60, as falhas rápidas (conexão recusada/resetada, DNS, HTTP 502/503/504) são repetidas até 3 tentativas, com esperas de 0,5 s e 1,5 s, sempre com o mesmo payload (o core é idempotente pelo `event_id`). Timeout e 4xx não repetem. Cada log de falha traz `attempt=N/3`. O campo `core_sync_status` da resposta vale:

| Valor | Significado | Log |
|---|---|---|
| `synced:<status>` | O core respondeu 2xx | INFO `document_received_core_synced` com `elapsed_ms` |
| `timeout` | O com parou de esperar; **o core pode ter criado o documento** | WARNING `document_received_core_sync_timeout` |
| `failed` | Erro HTTP (exceto 409) ou de rede | WARNING `document_received_core_sync_failed` com `http_status`, `error_type` e `error` |
| `disabled` | `BACKEND_CORE_DOCUMENT_RECEIVED_URL` vazio | — |

Um 409 do core (duplicado) vira 409 para quem chamou, sem evento e sem original no storage. O erro vai no texto do log: sem formatter próprio, o `extra` não aparece.

Se a última tentativa terminar em `timeout` ou `failed`, o com grava o marcador `documents/{slug}/{id}/pending-core-sync.json` (WARNING `document_pending_core_sync_marker_written`), e o `replay_pending_ingest` do core cria o documento depois (ver "Replay das pendências do com" no backend-core). Se a gravação do marcador falhar, sai um ERROR `document_pending_core_sync_marker_failed`, e o upload responde como antes.

---

## Serviço de OCR (`backend-ocr`)

### Tecnologia

| Item | Valor |
|---|---|
| Framework | FastAPI 0.115.0 |
| Porta | 8080 |

### Autenticação (AR-64)

Só o backend-core chama o backend-ocr (pod web: lista de motores e extração manual; worker: OCR e extração da fila). As rotas de negócio (`POST /api/v1/process`, `GET /api/v1/engines` e `POST /api/v1/extract`) exigem `Authorization: Bearer <DOCUPARSE_INTERNAL_SERVICE_TOKEN>`. O core manda o header em todas as chamadas (`documents/services/service_errors.py:internal_service_headers`). As regras ficam em `shared/docuparse_auth/internal_token.py` (comparação com `hmac.compare_digest`) e a dependência FastAPI fica em `api/internal_auth.py`:

| Situação | Resposta |
|---|---|
| Bearer correto | passa |
| Bearer errado | 401, em qualquer modo |
| Sem header, `DOCUPARSE_INTERNAL_TOKEN_MODE=enforce` (padrão) | 401 |
| Sem header, `DOCUPARSE_INTERNAL_TOKEN_MODE=warn` | passa e loga WARNING `internal_token_missing path=...` |
| Token não configurado fora de dev | 503 e ERROR `internal_token_not_configured` (mais um ERROR no startup) |
| Token não configurado com `DEPLOYMENT_ENVIRONMENT` dev/local/test | aberto |

`/health`, `/ready` (probes) e `/` ficam abertos. O 401 vira `PermanentServiceError` no core, e o documento falha sem retry. Por isso, num rollout em que o core antigo ainda chama sem o token, e numa rotação do token, use `warn` e volte para `enforce` depois que os `internal_token_missing` pararem. A troca na ConfigMap só vale depois de um `kubectl rollout restart` do ocr, e o restart tem que vir **depois** do sync do ArgoCD: confira antes com `kubectl -n <ns> get cm docuparser-config -o jsonpath='{.data.DOCUPARSE_INTERNAL_TOKEN_MODE}'`. O modo não aparece no log de startup (é lido da env a cada request); para confirmar o que vale no pod, `kubectl -n <ns> exec deploy/docuparser-ocr -- printenv DOCUPARSE_INTERNAL_TOKEN_MODE`. Em hml e prod está em `enforce` desde 2026-11-30 (0.0.18).

No k8s, a NetworkPolicy `docuparser-ocr-ingress` (`apps/docuparser/{hml,prod}/network-policy.yaml`) só deixa entrar os pods `app=docuparser-core` e `app=docuparser-core-worker` (AR-74, metade interna). Core e com ainda não têm policy (AR-74b). O controlador de NetworkPolicy do k3s (kube-router) está ativo (validado em 2026-11-30 em hml e prod) e **rejeita** o tráfego bloqueado: do pod do com, uma chamada ao ocr dá `Connection refused` na hora, não timeout. Teste: `kubectl -n <ns> exec deploy/docuparser-com -- python -c "import urllib.request as u; u.urlopen('http://docuparser-ocr:8080/health', timeout=5)"` deve falhar, e o mesmo do `deploy/docuparser-core -c docuparser-core` deve dar 200. As probes do kubelet passam.

### Engines de OCR disponíveis

| Engine | Uso |
|---|---|
| Docling | PDFs digitais (alta qualidade) |
| OpenRouter (Qwen, DeepSeek, Gemini) | Visão computacional via API |
| Tesseract | Fallback gratuito |
| PaddleOCR | Multi-idioma |
| EasyOCR | Deep learning OCR |

### Endpoints

| Método | Endpoint | Descrição |
|---|---|---|
| `POST` | `/api/v1/process` | Processar documento com OCR (422 para PDF escaneado acima do limite de páginas) |
| `GET` | `/api/v1/engines` | Listar engines disponíveis |
| `GET` | `/health` | Health check |

### PDF escaneado: memória e limite de páginas (AR-37)

O OCR por imagem (openrouter a 300 DPI, tesseract a 160 DPI) renderiza o PDF **uma página
por vez** (`infrastructure/pdf_pages.py:iter_pdf_page_images`), e cada página é enviada antes
de a próxima ser gerada. O pico de memória é de uma página (~26 MB de bitmap A4 a 300 DPI, mais
as cópias), e não cresce com o número de páginas. Antes, todas as páginas iam para uma lista:
um PDF escaneado de 170 páginas pedia uns 4 GB e o pod morria por OOM (limit de 1536Mi).

Antes de renderizar, o número de páginas é comparado com `OCR_MAX_SCANNED_PAGES` (padrão 15; era 30 até o AR-88:
a ~17 s por página no OpenRouter, um PDF de 23 páginas levou 383 s e o core já tinha desistido em
300 s, com a chamada paga perdida; 15 páginas dão ~255 s).
Acima dele, `ScannedPdfTooLargeError` sobe sem fallback (o tesseract esbarraria no mesmo
limite; o fallback do Docling com texto escasso também falha em vez de devolver o texto pobre),
e a rota responde **422** com "PDF escaneado com N páginas excede o limite de M páginas". O core
trata 4xx como permanente: o job `ocr` termina `failed` na tentativa 1 e o documento vai para
OCR_FAILED com a mensagem em `metadata.processing_error`. PDF com camada de texto (Docling) não
passa pelo limite.

O limite também protege o prazo: o core espera no máximo 300 s pela resposta do OCR
(`ocr_client.py`) e o openrouter chama a API uma página por vez, em série. Ajuste o valor pela
latência por página observada nos logs (`OpenRouter page_N: X chars`).

### Retry do OpenRouter e texto incompleto (AR-89)

Cada chamada ao OpenRouter no OCR por imagem passa por `_post_openrouter`
(`infrastructure/engines/openrouter_engine.py`):

- **Repete:** HTTP 429, 500, 502, 503, 504, corpo 200 com `{"error": {"code": ...}}` (o
  OpenRouter devolve assim alguns erros do provedor) e erro de conexão. **Não repete:**
  timeout de leitura (já consumiu `timeout_s`) e os outros 4xx.
- **Espera:** o `Retry-After` em segundos, se vier; senão 2 s, 4 s… mais até 1 s de jitter, com
  teto de `OPENROUTER_RETRY_MAX_WAIT_SECONDS`. Um `Retry-After` maior que o teto desiste na hora.
- **Prazo:** `process_document` fixa o prazo do pedido em `OCR_DOCUMENT_BUDGET_SECONDS` desde a
  chegada (passa ao engine como `deadline_monotonic`, guardado num `ContextVar`). Retry que
  terminaria depois do prazo não é feito: o core desiste em `DOCUPARSE_OCR_TIMEOUT_SECONDS`.
- **Outro modelo:** esgotados os retries do primário com erro transitório, a página vai para
  `OPENROUTER_FALLBACK_MODEL` (`_fallback_reason=primary_model_transient_error`). Só funciona
  se o fallback for outro modelo; em hml e prod hoje os dois são o mesmo qwen.

A página que ainda falha não derruba o documento, mas entra em `_meta.completeness`:
`{complete, pages_total, pages_failed, pages_truncated}`. Conta como falha o erro na chamada, o
JSON ilegível e a página vazia no primário cujo fallback falhou (`fallback_error`). Página vazia
confirmada pelos dois modelos é página em branco. Texto incompleto gera WARNING
`openrouter_ocr_incomplete` no ocr. A resposta de `/api/v1/process` traz o resumo em
`ocr_completeness` (None nos outros engines e quando o fallback não substituiu o texto do
Docling). O core loga WARNING `ocr_text_incomplete` e grava o resumo em `ocr.completeness` no
JSON do texto bruto, que aparece no `ocr_metadata` do detalhe do documento. O status não muda.

### Leitura em faixas e qualidade do texto (boletos Banese e CREA-PE)

Dois boletos reais voltavam ruins e marcados `complete=true`: o do Banese (boleto pequeno em
imagem no meio de uma página de manual) trazia só os rótulos (Vencimento, Nosso número, Valor),
e o escaneado do CREA-PE trocava dígitos por letras (`3O/O5/2OZG`, `OZ.SIZ.SSS/SOOI-ZO`), pulava
a coluna da esquerda (CNPJ, endereço e CEP do beneficiário) e terminava num laço `BSOBBZI…`.

- **Causa principal:** `frequency_penalty: 0.3` no payload do OCR. Num OCR os dígitos se repetem
  muito, e a penalidade empurrava o modelo para letras parecidas e, no limite, para fora dos
  valores. Foi removida; com ela fora, o qwen2.5-vl-72b lê os valores dos dois boletos.
- **Faixas** (`infrastructure/page_regions.py`): a página é recortada para o conteúdo e, se for
  alta (≥ 1000 px e altura > 0,75 × largura), cortada em faixas horizontais (A4 em retrato dá 2)
  no meio do maior espaço em branco perto de cada corte, para não partir linha de texto. Região
  mais estreita que 1600 px é ampliada (até 2,5×), para o boleto pequeno embutido. Lida inteira,
  a página do CREA-PE perdia a coluna da esquerda, mesmo sem a penalidade. Os tokens de imagem
  acompanham os pixels, então o custo é o mesmo; são duas chamadas por página, em série.
- **Qualidade** (`infrastructure/ocr_quality.py`, `assess_ocr_text`): `labels_only` (3+ rótulos
  de boleto e nenhuma data nem valor), `repetition_loop` (trecho de 2–80 caracteres repetido 8+
  vezes, somando 200+) e `garbled_numbers` (2+ datas, CNPJs ou valores escritos com O, I, Z, S,
  B, G, D no lugar de dígitos). O laço é cortado na resposta (`cap_repetition_loops`) e a página
  fica marcada.
- **Releitura:** página com problema é relida uma vez em faixas mais finas (n+1, mínimo 2,
  máximo 4), se faltarem 60 s ou mais para o prazo do documento. Fica a leitura com menos
  problemas; o que sobrar vai para `pages_low_quality` e `quality_issues` em
  `_meta.completeness`, com `complete=false`. Cada página leva `bands` e, quando houve,
  `quality_retry` (`issues_before`, `issues_after`, `skipped`).
- **Rede de segurança:** `process_document` roda `assess_ocr_text` no texto final de qualquer
  engine. Com problema, `ocr_completeness` vira `complete=false` com `text_quality_issues`
  (criando o resumo para os engines que não medem completude) e o ocr loga
  `ocr_text_low_quality`. O core inclui os dois campos no WARNING `ocr_text_incomplete`; o
  aviso do front (`OcrIncompleteAlert`) mostra a linha genérica para esse caso.

Testes: `tests/test_ocr_quality.py` (sem rede) e `tests/test_real_pdf_ocr.py`, cujos testes no
OpenRouter só rodam com `RUN_REAL_OCR=1` e os PDFs montados (instruções no próprio arquivo).
---

## Extração de campos com LLM (backend-ocr `/api/v1/extract`)

Até o AR-50 (decisão D-02, 2026-12) a extração era um serviço próprio, o
`langextract-service` (porta 8091). Ele foi fundido no backend-ocr para concentrar as
chamadas pagas ao OpenRouter, o rate limit e o custo num lugar só. O core chama
`POST {BACKEND_OCR_URL}/api/v1/extract` (`documents/services/langextract_client.py`; o
nome do cliente e a rota manual `…/langextract` do core ficaram).

| Item | Valor |
|---|---|
| Código | `backend-ocr/api/routes/extract.py` (HTTP) e `backend-ocr/domain/llm_extractor.py` |
| Modelo | `EXTRACTION_MODEL` (obrigatório; sem fallback para `OPENROUTER_MODEL`, que é o modelo de visão do OCR) |
| Timeout da chamada ao LLM | `OPENROUTER_TIMEOUT` (padrão 60 s, por leitura) |
| Read timeout do core | `DOCUPARSE_EXTRACTION_TIMEOUT_SECONDS` (padrão 300) |

`POST /api/v1/extract` exige o token interno, como as outras rotas do backend-ocr (ver
"Autenticação (AR-64)"). Falha do LLM vira 503 quando vale repetir (429, 5xx, conexão; o
core trata como transitório) e 500 nos outros casos (permanente, o job fica `failed`). Sem
`EXTRACTION_MODEL` o ocr loga WARNING no startup e o `/extract` responde 500; o `/ready`
não olha essa variável, porque o OCR funciona sem ela. Os logs do extrator saem como
`llm_extractor.<evento>` (antes `langextract.llm_extractor.<evento>`).

### Como funciona a extração

1. Recebe `raw_text` + `schema_definition` (campos esperados)
2. Envia para o LLM via OpenRouter com prompt estruturado
3. Retorna `fields` (JSON com valores extraídos) + `confidence`

### Seleção automática de schema (backend-core)

A função `_resolve_schema_for_extraction()` em `ocr_processor.py` segue a hierarquia:

1. `LayoutConfig` pelo `document.layout` explícito (configuração do admin)
2. Classificador de texto (`_classify_raw_text`) — detecta nota fiscal, boleto, conta de água
3. `LayoutConfig` pelo `document_type` (fallback)

---

## Banco de Dados

### Tecnologia

| Item | Valor |
|---|---|
| SGBD | PostgreSQL 16 |
| ORM | Django ORM |
| Migrations | Django Migrations |

### Entendendo as formas de acesso

> **Importante**: o PostgreSQL **não é um servidor web**. Tentar abri-lo no navegador pelo endereço `http://localhost:5432` não funciona — essa porta usa o protocolo proprietário do Postgres, não HTTP. Para visualizar o banco você precisa de uma ferramenta cliente.

O projeto já inclui o **pgAdmin**, uma ferramenta de administração do PostgreSQL com interface web, que sobe junto com os demais serviços via Docker Compose.

---

### Opção 1 — pgAdmin (via navegador, recomendado)

O pgAdmin é um painel web para explorar e consultar o banco de dados. Ele já faz parte do `docker-compose.yml` e **sobe automaticamente** com os demais serviços.

#### Passo a passo

**1. Suba os serviços normalmente:**

```bash
cd docuparse-project/
sudo docker compose up --build
```

**2. Acesse o pgAdmin no navegador:**

```
http://localhost:5050
```

**3. Faça login com as credenciais padrão:**

| Campo | Valor |
|---|---|
| E-mail | `admin@docuparse.com` |
| Senha | `admin123` |

**4. Registre o servidor do banco de dados:**

Ao entrar pela primeira vez, o pgAdmin estará vazio. Você precisa conectá-lo ao PostgreSQL que está rodando no Docker:

- No menu lateral, clique com o botão direito em **Servers** → **Register** → **Server...**
- Na aba **General**: dê um nome ao servidor, por exemplo `docuparse-local`
- Na aba **Connection**, preencha:

| Campo | Valor |
|---|---|
| Host name/address | `postgres` |
| Port | `5432` |
| Maintenance database | `docuparse` |
| Username | `docuparse` |
| Password | `docuparse` |

> **Por que `postgres` e não `localhost`?** Porque o pgAdmin e o PostgreSQL estão na mesma rede Docker interna (`docuparse-network`). Dentro dessa rede, o banco é identificado pelo nome do serviço `postgres`, e não por `localhost`.

- Clique em **Save**. O servidor aparecerá no painel lateral.

**5. Navegue pelas tabelas:**

```
Servers
  └── docuparse-local
        └── Databases
              └── docuparse
                    └── Schemas
                          └── public
                                └── Tables
```

Clique em qualquer tabela com o botão direito → **View/Edit Data** → **All Rows** para visualizar os dados.

---

### Opção 2 — Terminal (psql)

```bash
# Abrir console SQL diretamente no container (sem instalar nada localmente)
sudo docker compose exec postgres psql -U docuparse -d docuparse
```

Comandos úteis dentro do `psql`:

```sql
\dt                        -- listar todas as tabelas
\d documents_document      -- ver colunas da tabela
\q                         -- sair

-- Exemplos de consultas
SELECT id, original_filename, status FROM documents_document ORDER BY created_at DESC LIMIT 10;
SELECT * FROM users_permission;
```

---

### Opção 3 — Cliente externo (DBeaver, TablePlus, DataGrip)

Se preferir usar um cliente instalado na sua máquina, configure a conexão apontando para `localhost`:

| Parâmetro | Valor padrão |
|---|---|
| Host | `localhost` |
| Porta | `5432` |
| Banco | `docuparse` |
| Usuário | `docuparse` |
| Senha | `docuparse` |

> Os valores são configuráveis via variáveis `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` no `.env`.

---

## Estrutura do Banco de Dados

### `documents_tenant`

Representa uma organização (tenant) no sistema multi-tenant.

| Campo | Tipo | Nullable | PK | FK | Descrição |
|---|---|---|---|---|---|
| id | UUID | Não | Sim | — | Identificador único |
| slug | SlugField(50) | Não | — | — | Identificador legível único |
| name | CharField(255) | Não | — | — | Nome da organização |
| is_active | Boolean | Não | — | — | Ativo/inativo |
| created_at | DateTimeField | Não | — | — | Data de criação |
| updated_at | DateTimeField | Não | — | — | Última atualização |

```sql
SELECT * FROM documents_tenant LIMIT 10;
SELECT * FROM documents_tenant WHERE slug = 'tenant-demo';
```

---

### `documents_document`

Documento recebido e seu status no pipeline.

| Campo | Tipo | Nullable | PK | FK | Descrição |
|---|---|---|---|---|---|
| id | UUID | Não | Sim | — | Identificador único |
| tenant_id | UUID | Não | — | tenant | Organização dona |
| status | CharField(64) | Não | — | — | Status do pipeline |
| channel | CharField(32) | Não | — | — | Canal de entrada (manual, email, whatsapp) |
| file_uri | CharField(1024) | Não | — | — | Caminho do arquivo no storage |
| raw_text_uri | CharField(1024) | Sim | — | — | Caminho do texto extraído pelo OCR |
| original_filename | CharField(255) | Sim | — | — | Nome original do arquivo |
| content_type | CharField(128) | Sim | — | — | MIME type (application/pdf, etc.) |
| size_bytes | BigInteger | Não | — | — | Tamanho do arquivo |
| sha256 | CharField(64) | Sim | — | — | Hash do arquivo |
| document_type | CharField(64) | Sim | — | — | Tipo detectado pelo OCR (digital_pdf, scanned_image, etc.) |
| layout | CharField(128) | Sim | — | — | Layout explícito (normalmente vazio) |
| correlation_id | UUID | Não | — | — | ID de correlação para rastreamento |
| received_at | DateTimeField | Não | — | — | Data de recebimento |
| metadata | JSONField | Não | — | — | Metadados extras |
| created_at | DateTimeField | Não | — | — | Data de criação |
| updated_at | DateTimeField | Não | — | — | Última atualização |

**Status possíveis:**

| Status | Descrição |
|---|---|
| RECEIVED | Recebido, aguardando OCR |
| OCR_COMPLETED | Texto extraído com sucesso |
| OCR_FAILED | Falha no OCR |
| LAYOUT_CLASSIFIED | Layout classificado |
| EXTRACTION_COMPLETED | Campos extraídos |
| VALIDATION_PENDING | Aguardando validação humana |
| APPROVED | Aprovado pelo operador |
| REJECTED | Rejeitado pelo operador |
| ERP_INTEGRATION_REQUESTED | Exportação para ERP solicitada |
| ERP_SENT | Enviado ao ERP com sucesso |
| ERP_FAILED | Falha no envio ao ERP |

```sql
SELECT id, original_filename, status, created_at FROM documents_document ORDER BY created_at DESC LIMIT 20;
SELECT * FROM documents_document WHERE status = 'VALIDATION_PENDING';
SELECT * FROM documents_document WHERE tenant_id = (SELECT id FROM documents_tenant WHERE slug = 'tenant-demo');
```

---

### `documents_extractionresult`

Resultado da extração de campos de um documento.

| Campo | Tipo | Nullable | PK | FK | Descrição |
|---|---|---|---|---|---|
| id | UUID | Não | Sim | — | Identificador único |
| document_id | UUID | Não | — | document (1:1) | Documento pai |
| schema_id | CharField(128) | Não | — | — | ID do schema usado (ex: `nota_fiscal_default`) |
| schema_version | CharField(32) | Não | — | — | Versão do schema |
| fields | JSONField | Não | — | — | Campos extraídos (valor + confiança) |
| confidence | Float | Não | — | — | Confiança geral (0.0–1.0) |
| requires_human_validation | Boolean | Não | — | — | Se precisa de revisão humana |
| created_at | DateTimeField | Não | — | — | Data de criação |
| updated_at | DateTimeField | Não | — | — | Última atualização |

```sql
SELECT d.original_filename, e.schema_id, e.confidence, e.fields
FROM documents_extractionresult e
JOIN documents_document d ON d.id = e.document_id
ORDER BY e.created_at DESC LIMIT 10;
```

---

### `documents_validationdecision`

Decisão tomada por um operador sobre um documento.

| Campo | Tipo | Nullable | PK | FK | Descrição |
|---|---|---|---|---|---|
| id | UUID | Não | Sim | — | Identificador único |
| document_id | UUID | Não | — | document | Documento avaliado |
| decided_by_id | Integer | Não | — | auth_user | Usuário que decidiu |
| decision | CharField(32) | Não | — | — | approved / rejected / corrected |
| corrected_fields | JSONField | Sim | — | — | Campos corrigidos pelo operador |
| notes | TextField | Sim | — | — | Observações |
| created_at | DateTimeField | Não | — | — | Data da decisão |

```sql
SELECT d.original_filename, v.decision, v.notes, v.created_at
FROM documents_validationdecision v
JOIN documents_document d ON d.id = v.document_id
ORDER BY v.created_at DESC LIMIT 20;
```

---

### `documents_schemaconfig`

Schema de extração de campos (define quais campos extrair).

| Campo | Tipo | Nullable | PK | FK | Descrição |
|---|---|---|---|---|---|
| id | UUID | Não | Sim | — | Identificador único |
| tenant_id | UUID | Não | — | tenant | Organização dona |
| schema_id | CharField(128) | Não | — | — | Identificador do schema (ex: `nota_fiscal_default`) |
| version | CharField(32) | Não | — | — | Versão do schema |
| definition | JSONField | Não | — | — | Definição dos campos esperados |
| is_active | Boolean | Não | — | — | Ativo/inativo |

```sql
SELECT schema_id, version, is_active FROM documents_schemaconfig;
```

---

### `documents_layoutconfig`

Associa um tipo de layout/documento a um schema de extração.

| Campo | Tipo | Nullable | PK | FK | Descrição |
|---|---|---|---|---|---|
| id | UUID | Não | Sim | — | Identificador único |
| tenant_id | UUID | Não | — | tenant | Organização dona |
| schema_config_id | UUID | Não | — | schemaconfig | Schema associado |
| layout | CharField(128) | Não | — | — | Chave do layout |
| document_type | CharField(64) | Não | — | — | Tipo de documento OCR |
| confidence_threshold | Float | Não | — | — | Limiar de confiança |
| is_active | Boolean | Não | — | — | Ativo/inativo |

```sql
SELECT lc.layout, lc.document_type, sc.schema_id
FROM documents_layoutconfig lc
JOIN documents_schemaconfig sc ON sc.id = lc.schema_config_id;
```

---

### `users_role`

Papel de acesso com permissões associadas.

| Campo | Tipo | Nullable | PK | FK | Descrição |
|---|---|---|---|---|---|
| id | UUID | Não | Sim | — | Identificador único |
| name | CharField(128) | Não | — | — | Nome da role (único) |
| created_at | DateTimeField | Não | — | — | Data de criação |

### `users_permission`

Permissão granular do sistema.

| Campo | Tipo | Nullable | PK | FK | Descrição |
|---|---|---|---|---|---|
| id | UUID | Não | Sim | — | Identificador único |
| code | CharField(64) | Não | — | — | Código único (ex: `documents.send`) |
| description | CharField(255) | Não | — | — | Nome legível |

**Permissões disponíveis:**

| Código | Descrição |
|---|---|
| `inbox.view` | Visualizar Inbox |
| `documents.send` | Enviar Documentos |
| `documents.validate` | Validar Documentos |
| `models.create` | Criar Modelos |
| `models.edit` | Editar Modelos |
| `operations.access` | Dashboard de processos e retry de etapas |
| `users.manage` | Gerenciar Usuários |
| `roles.manage` | Gerenciar Roles |

```sql
SELECT * FROM users_permission;
SELECT r.name, p.code FROM users_role r
JOIN users_role_permissions rp ON rp.role_id = r.id
JOIN users_permission p ON p.id = rp.permission_id
ORDER BY r.name, p.code;
```

---

### `documents_userprofile`

Vínculo entre o usuário Django e uma organização (tenant) + role.

| Campo | Tipo | Nullable | PK | FK | Descrição |
|---|---|---|---|---|---|
| id | UUID | Não | Sim | — | Identificador único |
| user_id | Integer | Não | — | auth_user | Usuário Django |
| tenant_id | UUID | Não | — | tenant | Organização |
| role_ref_id | UUID | Sim | — | users_role | Role do usuário |

```sql
SELECT u.username, u.email, t.slug AS tenant, r.name AS role
FROM documents_userprofile up
JOIN auth_user u ON u.id = up.user_id
JOIN documents_tenant t ON t.id = up.tenant_id
LEFT JOIN users_role r ON r.id = up.role_ref_id;
```

---

## Eventos e Mensageria

O processamento de documentos **não** passa pelo barramento: o backend-core chama o backend-ocr (OCR e
extração) por HTTP, em processo (ver "Processamento em segundo plano"). O pipeline antigo por
Redis Streams (workers de OCR, layout e extração e o `consume_events` do core) e o Camunda foram
removidos em 11/2026.

O barramento (Redis Streams, com fallback para arquivos locais em desenvolvimento) continua recebendo
os eventos abaixo. Os eventos de ERP também são usados como mensagens dentro do próprio core.
Só o backend-core e o backend-com publicam; o backend-ocr não usa Redis.
Nenhum serviço lê as streams. Cada `XADD` usa `MAXLEN ~ N` (aproximado), e assim a stream guarda só os
eventos recentes (N = `DOCUPARSE_EVENT_STREAM_MAXLEN`, padrão 10000; `0` desliga o corte).

### Eventos disponíveis

| Evento | Publicado por | Consumido por |
|---|---|---|
| `document.received` | backend-com | ninguém no barramento (o mesmo payload vai ao core por HTTP, `BACKEND_CORE_DOCUMENT_RECEIVED_URL`) |
| `erp.integration.requested` | backend-core | backend-core (conector do ERP, em processo, com o tenant) |
| `erp.sent` | backend-core | backend-core |
| `erp.failed` | backend-core | backend-core |
| `erp.send.confirmed` | backend-core | histórico do documento (quem confirmou o envio e quando) |
| `erp.send.retried` | backend-core | histórico do documento (quem repetiu o envio e quando) |
| `erp.dry_run` | backend-core | histórico do documento (simulação: nada foi enviado ao ERP) |

---

## Observabilidade e Rastreamento Distribuído

O sistema usa **OpenTelemetry** para rastreamento distribuído (tracing) entre todos os processos de runtime: `backend-com`, `backend-core`, `backend-ocr` e `frontend`. O objetivo é reconstruir, por um único `trace_id`, o caminho completo — síncrono e assíncrono — que uma requisição percorre entre serviços.

### Componentes

- **OTel Collector** (`otel/opentelemetry-collector-contrib`, serviço `otel-collector` no `docker-compose.yml`): recebe spans via OTLP (gRPC `:4317` / HTTP `:4318`) de todos os serviços, aplica redação básica de atributos e *tail sampling*, e exporta para o Jaeger. Nenhum serviço de aplicação fala diretamente com o Jaeger — trocar o backend de armazenamento no futuro (Grafana Tempo, Honeycomb, etc.) é apenas mudança de configuração do Collector.
- **Jaeger** (`jaegertracing/all-in-one`, serviço `jaeger`): armazenamento e UI de visualização de traces, `http://localhost:16686`.

### Bootstrap

Cada serviço Python chama `configure_tracing(service_name)` (`shared/docuparse_observability/tracing.py`) uma única vez no bootstrap, o que cria um `TracerProvider` com `Resource` (`service.name`, `service.version`, `deployment.environment`), habilita a instrumentação automática relevante (`FastAPIInstrumentor`/`DjangoInstrumentor`, `RequestsInstrumentor`/`HTTPXClientInstrumentor`, `RedisInstrumentor`) e registra:

1. `RedactingSpanProcessor` — remove/mascara atributos sensíveis (corpo de request/response, `Authorization`, chaves `_token`/`_secret`/`_password`) antes de qualquer exportação.
2. `BatchSpanProcessor` com exporter OTLP de timeout curto (1-2s) — exportação sempre assíncrona/não-bloqueante: se o Collector estiver indisponível, spans são descartados em background, sem afetar a resposta ao usuário.

O frontend usa o equivalente em JS (`frontend/src/shared/lib/tracing.ts`, `@opentelemetry/sdk-trace-web`), inicializado em `frontend/src/app/main.tsx`.

### Propagação através das fronteiras assíncronas

- **HTTP síncrono**: cabeçalho `traceparent`/`tracestate` (W3C Trace Context), propagado automaticamente pelas instrumentações de cliente HTTP.
- **Eventos (Redis Streams)**: campo `trace_context: dict[str, str] | None` no schema base de evento (`contracts/events/schemas.py`), populado na publicação (`EventBus.publish()`) e usado no consumo para criar um `Span Link` (não parent-child, para não inflar a duração aparente do span de origem através da espera na fila).
- **Fila durável do core**: o job não guarda o contexto da requisição, então o span `jobqueue.<step>` do worker começa um trace novo (com `jobqueue.job_id` e `document.id` como atributos para correlacionar). Até o AR-34, o pool em memória ligava os dois com `capture_current_span_link()`; levar o `traceparent` no `payload` do job é uma melhoria possível.

### Redação e segurança de dados sensíveis

Nenhum atributo de span pode conter conteúdo de documento, dado pessoal ou credencial. Isso é garantido em duas camadas: o `RedactingSpanProcessor` (em processo, antes da exportação) e uma allowlist estrita no `otel-collector-config.yaml` (defesa em profundidade — qualquer atributo fora da allowlist é descartado no Collector, mesmo que escape da primeira camada).

### Amostragem (tail sampling)

O Collector aplica `tailsamplingprocessor` (`otel-collector-config.yaml`) com duas políticas avaliadas em OR:

1. Retém **100%** dos traces com qualquer span em status `ERROR`.
2. Retém uma fração probabilística configurável do restante, via `OTEL_TAIL_SAMPLING_PERCENTAGE` (padrão `100` em dev; reduzir em produção para controlar volume sem nunca perder um trace com erro).

### Correlação com logs

`log_event()` (`shared/docuparse_observability/__init__.py`) anexa automaticamente `trace_id`/`span_id` do span ativo, quando existir, permitindo saltar de um log de erro para o trace completo no Jaeger.

O backend-com chama `configure_service_logging()` (mesmo módulo) no import do `api/app.py`: põe um handler no root com o formato do backend-ocr (`asctime - name - levelname - message`) e o nível de `DOCUPARSE_LOG_LEVEL` (padrão `INFO`). Antes do AR-68 ele não configurava logging: o uvicorn só configura os loggers dele, então o INFO da aplicação sumia e o WARNING saía pelo handler de último recurso do Python, sem o `extra`. O core manda `metadata.tenant_id` (o schema do tenant, mesmo valor do `tenant=` do worker) e `metadata.document_id` no `POST /api/v1/extract`, e o extrator do backend-ocr os põe nos seus logs. Os valores extraídos (`fields_produced`) só aparecem em `DEBUG`, porque são dados do documento. O backend-ocr usa `logging.basicConfig` em INFO e não lê `DOCUPARSE_LOG_LEVEL`.

### Variáveis de ambiente

| Variável | Onde é usada | Descrição |
|---|---|---|
| `USE_TELEMETRY` | Todos os serviços (exceto `otel-collector`) | Liga/desliga o tracing (`configure_tracing()` e as instrumentações de biblioteca). Padrão `false` — só ativa exportação/instrumentação quando setada como `true`/`1`/`yes`/`on`. Permite rodar sem um Collector disponível (ex.: servidores onde ele ainda não foi instalado). O `docker-compose.yml` local seta `true` por padrão, já que sobe o `otel-collector` junto |
| `OTEL_SERVICE_NAME` | Todos os serviços | Nome do serviço no atributo de resource `service.name` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Todos os serviços | Endpoint do Collector (padrão `http://otel-collector:4317`) |
| `DEPLOYMENT_ENVIRONMENT` | Todos os serviços | Popula `deployment.environment` (dev/staging/production). No backend-core e no backend-ocr, `development`/`dev`/`local`/`test` também libera os endpoints internos sem `DOCUPARSE_INTERNAL_SERVICE_TOKEN`. Ausente conta como produção |
| `OTEL_TAIL_SAMPLING_PERCENTAGE` | `otel-collector` | % de traces sem erro retidos pelo tail sampling (padrão `100`) |

Ver `docs/specs/020-opentelemetry-tracing/quickstart.md` para o passo a passo completo de validação local (subir o stack, disparar uma requisição, localizar o trace no Jaeger, validar resiliência e ausência de dados sensíveis).

---

## Autenticação e Permissões

### JWT

| Parâmetro | Valor |
|---|---|
| Access token lifetime | 15 minutos |
| Refresh token lifetime | 7 dias |
| Rotação de refresh tokens | Ativada |
| Blacklist após rotação | Ativada |

### Fluxo de autenticação

1. `POST /api/auth/login` com `{ "email": "...", "password": "..." }`
2. Resposta: `{ "access": "<token>", "refresh": "<token>", "user": {...} }`
3. Incluir no header: `Authorization: Bearer <access_token>`
4. Renovar com `POST /api/auth/refresh` usando o `refresh` token

### Modelo de permissões

```
auth_user (Django built-in)
    └── documents_userprofile
            ├── tenant   (organização)
            └── role_ref → users_role
                              └── permissions (M2M) → users_permission
```

O front-end verifica permissões via `GET /api/auth/me` que retorna o perfil completo com a lista de `permissions[]`.

---

## Variáveis de Ambiente

Arquivo: `docuparse-project/.env`

### Banco de Dados

| Variável | Padrão | Descrição |
|---|---|---|
| `POSTGRES_DB` | `docuparse` | Nome do banco |
| `POSTGRES_USER` | `docuparse` | Usuário |
| `POSTGRES_PASSWORD` | `docuparse` | Senha |
| `POSTGRES_HOST` | `postgres` | Host (nome do serviço Docker) |
| `POSTGRES_PORT` | `5432` | Porta |

### Redis

| Variável | Padrão | Descrição |
|---|---|---|
| `REDIS_URL` | `redis://redis:6379/0` | URL de conexão (só backend-core e backend-com) |
| `DOCUPARSE_EVENT_STREAM_MAXLEN` | `10000` | Teto aproximado de cada stream (`XADD MAXLEN ~`). `0` desliga o corte |

### MinIO (Object Storage)

| Variável | Padrão | Descrição |
|---|---|---|
| `MINIO_ROOT_USER` | `docuparse` | Usuário root |
| `MINIO_ROOT_PASSWORD` | `docuparse-local` | Senha root |

### LLM / OCR

| Variável | Padrão | Descrição |
|---|---|---|
| `OPENROUTER_API_KEY` | — | Chave da API OpenRouter (obrigatória para OCR e extração) |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | URL base da API |
| `OPENROUTER_MODEL` | `qwen/qwen2.5-vl-72b-instruct` | Modelo de visão para OCR |
| `OPENROUTER_FALLBACK_MODEL` | `qwen/qwen2.5-vl-72b-instruct` | Modelo fallback |
| `OCR_MAX_SCANNED_PAGES` | `15` | Máximo de páginas de um PDF no OCR por imagem (backend-ocr). Acima disso: HTTP 422, sem renderizar, e o documento vai para OCR_FAILED na 1ª tentativa (AR-37). Tem de caber em `DOCUPARSE_OCR_TIMEOUT_SECONDS` a ~17 s por página (AR-88) |
| `DOCUPARSE_CORE_SYNC_TIMEOUT_SECONDS` | `15` | Timeout do aviso síncrono do backend-com ao core (`BACKEND_CORE_DOCUMENT_RECEIVED_URL`). Estourou: `core_sync_status=timeout`, e o core pode ter criado o documento (AR-68) |
| `DOCUPARSE_OCR_TIMEOUT_SECONDS` | `300` | Read timeout do core na chamada ao backend-ocr (`/api/v1/process`). Permanente como o da extração; fica abaixo do drain de 330 s do worker. Subir só junto com o drain (AR-88) |
| `OPENROUTER_RETRY_MAX_ATTEMPTS` | `3` | Tentativas por modelo e por página no OCR do OpenRouter para 429/5xx/conexão (backend-ocr, AR-89) |
| `OPENROUTER_RETRY_MAX_WAIT_SECONDS` | `20` | Teto da espera entre tentativas; `Retry-After` maior que isso desiste sem esperar (AR-89) |
| `OCR_DOCUMENT_BUDGET_SECONDS` | `270` | Prazo do pedido de OCR para os retries do OpenRouter (backend-ocr). Tem de ficar abaixo de `DOCUPARSE_OCR_TIMEOUT_SECONDS`; subir junto com ele (AR-89) |
| `DOCUPARSE_EXTRACTION_TIMEOUT_SECONDS` | `300` | Read timeout do core na chamada de extração (backend-ocr `/api/v1/extract`; antes 120 s fixos). O `ReadTimeout` é permanente: a extração falha na 1ª tentativa e o retry é manual, pelo botão "Tentar extração de novo" no modal de logs da ingestão (AR-39) |
| `EXTRACTION_MODEL` | `deepseek/deepseek-chat-v3-0324:free` (compose) | Modelo de texto da extração no backend-ocr. Era `LANGEXTRACT_MODEL` até o AR-50 |

### Admin

| Variável | Padrão | Descrição |
|---|---|---|
| `DOCUPARSE_ADMIN_EMAIL` | `admin@docuparse.com` | E-mail do admin inicial |
| `DOCUPARSE_ADMIN_PASSWORD` | `admin123` | Senha do admin inicial |
| `DOCUPARSE_ADMIN_USERNAME` | `admin` | Username do admin inicial |

### Escrita no Superlógica

A despesa de um documento aprovado é lançada no Superlógica pelo pacote `erp_export`
(separado de `erp_import`, que só lê). Os tokens do tenant são de um ambiente real, então
**todo padrão é o mais seguro**: nada é enviado sem que as travas abaixo permitam.

| Modo (`superlogica_mode`) | O que faz |
|---|---|
| `disabled` (padrão) | Não integra. A aprovação só registra o pedido, como sempre. |
| `mock` | Responde com um `external_id` falso, sem rede. A aprovação integra sozinha. |
| `sandbox` | Envia a um ambiente de teste. O analista confirma antes do primeiro envio. |
| `live` | Envia ao Superlógica de produção. Mesma confirmação do analista. |

Travas, todas obrigatórias para um envio real:

- **`superlogica_dry_run`** (ligado por padrão): monta e valida a despesa e não envia. Fica na tela de integrações.
- **Sandbox:** só envia a um host listado em `SUPERLOGICA_SANDBOX_HOSTS` (vazio por padrão). O Superlógica não tem host de teste próprio, então o host de produção só é aceito se também estiver nessa lista **e** `SUPERLOGICA_SANDBOX_CONDOMINIUMS` listar os condomínios de teste; o conector recusa despesa de qualquer outro condomínio (antes da consulta e de novo no corpo do POST).
- **Live:** exige a habilitação do tenant (`erp_live_writes`, nunca pela API), `SUPERLOGICA_LIVE_WRITES=1` no servidor e o contrato de escrita verificado em ambiente de teste (`erp_export/payload.py: CONTRACT_VERIFIED`, hoje `False`).
- O escritor só conhece um endpoint de escrita (`POST despesas`), nunca repete um POST sozinho e nunca registra token nem corpo.

| Variável | Padrão | Descrição |
|---|---|---|
| `SUPERLOGICA_SANDBOX_HOSTS` | vazio | Hosts autorizados para o modo `sandbox`, separados por vírgula |
| `SUPERLOGICA_SANDBOX_CONDOMINIUMS` | vazio | Ids (do ERP) dos condomínios de teste em que o modo `sandbox` pode lançar no host de produção, separados por vírgula |
| `SUPERLOGICA_LIVE_WRITES` | desligado | `1` libera o envio real no servidor (ainda exige a habilitação do tenant) |

O conector roda em processo (fila de segundo plano do core, como OCR e extração), sem depender
de um worker de eventos. Antes de enviar ele consulta o ERP (só leitura): o fornecedor precisa
existir e não pode haver despesa com o mesmo fornecedor, valor e vencimento. Se a resposta de um
envio se perder, a próxima tentativa acha a despesa no ERP e marca como enviada, sem reenviar.

### Processamento automático

| Variável | Padrão | Descrição |
|---|---|---|
| `DOCUPARSE_AUTO_PROCESS_OCR` | `true` | Disparar OCR automaticamente ao receber documento |
| `DOCUPARSE_AUTO_PROCESS_EXTRACTION` | `true` | Disparar extração automaticamente após OCR |
| `PAYMENT_MATCH_WINDOW_HOURS` | `72` | Janela, em horas antes e depois do recebimento, em que NF e boleto são candidatos a match |

### Segurança

| Variável | Padrão | Descrição |
|---|---|---|
| `DOCUPARSE_INTERNAL_SERVICE_TOKEN` | — | Token Bearer para comunicação entre serviços (com → core, core → backend-ocr). Obrigatório fora de dev: sem ele, os endpoints internos recusam chamadas anônimas com 503 (usuário com JWT continua passando) e o boot registra um erro. Só fica aberto quando `DEPLOYMENT_ENVIRONMENT` é `development`, `dev`, `local` ou `test` |
| `DOCUPARSE_INTERNAL_TOKEN_MODE` | `enforce` | backend-ocr (AR-64). `enforce` recusa (401) chamada sem o token. `warn` aceita sem header e loga `internal_token_missing`. Bearer errado é sempre 401. Use `warn` só no rollout e na rotação do token |
| `DOCUPARSE_EMAIL_WEBHOOK_TOKEN` | — | Token para validar webhooks de e-mail |
| `DOCUPARSE_WHATSAPP_WEBHOOK_TOKEN` | — | Token para validar webhooks WhatsApp |

### Integração E-mail (IMAP)

| Variável | Descrição |
|---|---|
| `imap_reader_host` | Host IMAP (ex: `imap.gmail.com`) |
| `imap_reader_username` | Usuário da conta de e-mail |
| `imap_reader_password` / `DOCUPARSE_IMAP_PASSWORD` | Senha da conta IMAP |
| `imap_reader_port` | Porta IMAP (padrão: `993`) |
| `imap_reader_folder` | Pasta a monitorar (padrão: `INBOX`) |

### Integração WhatsApp (Twilio)

| Variável | Descrição |
|---|---|
| `TWILIO_ACCOUNT_SID` | Account SID do Twilio |
| `TWILIO_AUTH_TOKEN` | Auth Token do Twilio |
| `TWILIO_API_KEY_SID` | API Key SID |
| `TWILIO_API_KEY_SECRET` | API Key Secret |

---

## Probes e resources no k3s

Manifestos em `apps/docuparser/{hml,prod}/docuparser-*/deployment.yaml`, no repo
`innovox-kubernetes-deployments` (AR-05). O frontend não roda no cluster (Cloudflare Pages).

| Serviço | Liveness | Readiness | Requests (CPU / memória) | Limite de memória |
|---|---|---|---|---|
| core | `GET /api/ocr/health` | `GET /api/ocr/ready` | 100m / 384Mi | 1Gi |
| core (initContainer `release`) | — | — | 100m / 384Mi | 1Gi |
| com | `GET /health` | `GET /ready` | 50m / 128Mi | 512Mi |
| ocr | `GET /health` | `GET /ready` | 100m / 256Mi | 1536Mi |
| core worker (fila) | exec `/tmp/worker-alive` < 90 s | — | 100m / 384Mi | 1Gi |
| CronJob do sweep | — | — | 50m / 256Mi | 512Mi |

- Os endpoints de health são estáticos e não pedem autenticação. No core, `/api/ocr/health`
  está liberado no `TenantMiddleware`, e `/api/ocr/ready` passa porque a requisição chega
  sem credencial. Não use `/api/ocr/diagnostics` como probe: ele consulta o banco e os outros
  serviços.
- Liveness: period 20 s, timeout 5 s, failure 3. Readiness: period 10 s, timeout 3 s,
  failure 3. O core tem também uma `startupProbe` de até 3 min (5 s × 36), para o caso de
  `DOCUPARSE_MIGRATE_ON_BOOT` ficar ligado. Com o initContainer `release`, as migrations
  terminam antes de o web subir.
- Não há limite de CPU, como no cortex: um limite estrangularia o pod nos picos. Os valores
  são estimativas. Ajuste com `kubectl top pods -n docuparser --containers`.
- **Rotas `async def` não podem chamar I/O bloqueante** (requests, urllib, imaplib, boto3,
  Tesseract). Isso para o event loop do uvicorn, o `/health` deixa de responder e a liveness
  reinicia o pod no meio do trabalho. Use `await run_in_threadpool(...)`, como no
  `/api/v1/process` e no `/api/v1/extract` do ocr e nas rotas de ingestão e de
  poll do com. Cada serviço tem um teste que confere que o `/health` responde enquanto a rota
  de trabalho está bloqueada.
