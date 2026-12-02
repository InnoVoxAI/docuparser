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
- A tag de imagem em hml é a 0.0.19 (`staging` @ `74cfd3f9c4`, 2026-12-01). Em prod continua a 0.0.18 (`main` @ `6bc76dd03d`, 2026-11-30). Não há tags git: compare o commit do CI Bot no repo
  k8s ("Updating the image tag") com o `git log origin/main`.
- Os testes do backend-com **falham com 401 quando rodados pelo `run_script.sh`**: o `.env`
  injeta credenciais que ativam a autenticação. Rode-os com `uv run --frozen --all-extras
  pytest -q`, sem o `.env`, como faz o CI (22 passed em 2026-11-27).
- Mudança na ConfigMap só chega ao pod com `kubectl rollout restart`, e o restart tem que vir **depois**
  do sync do ArgoCD (um só app, `docuparser`, cobre hml e prod). Confira o valor com `kubectl get cm`
  antes, e no pod com `printenv` depois. Na 28ª o primeiro restart de hml subiu ainda em `warn`.
- Em grep de logs, `401` casa com portas (`10.42.0.1:40172`). Use `'" 401'` para o access log.
- Afirmação incorreta de um scout, já corrigida: `process_document_view` é POST e não GET.
  O problema dele é estar sem autenticação.

## Próxima sessão (estado em 2026-12-02, 36ª sessão, depois do deploy)

**0.0.20 no ar em hml e prod** (bump `1235015`; `dev` → `staging` → `main` pelo usuário; CI de
`main` 46925322653 verde, deploy na ordem ocr → core → com). No repo k8s, o passo 1 (#16) e o passo 2
(#17) foram mergeados **juntos, antes do build**, e não depois do smoke como abaixo. Não houve efeito:
o core da 0.0.19 só perderia `LANGEXTRACT_SERVICE_URL` se reiniciasse antes da 0.0.20.

**Smoke de hml ok:** pods Ready sem restart (o ocr subiu 5 min antes do core), `EXTRACTION_MODEL`
no pod do ocr, `/ready` do ocr com os 6 motores (AR-72), CronJobs `Completed`, job 67 `extraction`
done na 1ª tentativa sem 404. O deployment `docuparser-langextract` já não existe em hml.

**Falta:**
- Em hml, conferir os campos do documento `aaca6dce…` na UI e o fim do job 68. Apagar o
  `svc/docuparser-langextract` e a `networkpolicy/docuparser-langextract-ingress`, se ainda existirem
  (`--ignore-not-found`).
- Em prod (`docuparser`), o mesmo smoke e a mesma limpeza.

O plano abaixo fica como histórico do desenho.


**AR-50..53 feitos em `dev` (`3644b05`), sem deploy.** O langextract-service foi fundido
no backend-ocr (`POST /api/v1/extract`), e o core chama `{BACKEND_OCR_URL}/api/v1/extract`. A
variável do modelo agora é `EXTRACTION_MODEL`. Detalhes em "Como ficou" na fase 3 do tasks.md e
na nota `decisions/AR-50..53 - langextract fundido no backend-ocr`.

Deploy da próxima versão (0.0.20), nesta ordem:
1. Repo k8s: mergear `chore/docuparser-extraction-model` (`01d6d77`) **antes** do build. O
   `envFrom` só é lido no start do pod, e o ocr novo sem `EXTRACTION_MODEL` responde 500 no
   `/extract`.
2. Promover `dev` → `staging` → `main`. O CI não builda mais o langextract; o pod dele fica na
   0.0.19 (o sed só troca a imagem do próprio serviço), sem chamador.
3. **Ordem do deploy:** o `ci.yaml` agora faz ocr → core → com (antes core → com → ocr), para o
   core novo não chamar um ocr sem `/api/v1/extract` (404 permanente). Cada job só grava a tag no
   repo k8s; o ArgoCD sincroniza depois, então a janela ficou pequena, não zero (o build do core
   leva minutos, e o ocr costuma terminar o rollout antes). O que falhar nela, refaça pelo botão
   "Tentar extração de novo".
4. Smoke em hml: upload até VALIDATION_PENDING com campos extraídos; `kubectl logs` do ocr com
   `llm_extractor.llm_call_success`; nenhum tráfego no pod do langextract.
5. Depois do smoke: mergear `chore/docuparser-remove-langextract` (`c198ea3`) e, como o ArgoCD
   roda com `prune: false`, apagar à mão `deploy/docuparser-langextract`,
   `svc/docuparser-langextract` e `networkpolicy/docuparser-langextract-ingress` em
   `docuparser-hml` e `docuparser`.

`.env` local (o agente não edita): trocar `LANGEXTRACT_MODEL` por `EXTRACTION_MODEL` e apagar
`LANGEXTRACT_SERVICE_URL`. O resto do plano da 35ª continua valendo (smoke de hml passos 3 e 5,
`staging`→`main`, AR-74b).

## Estado anterior (35ª sessão)

**AR-97 feito em `dev`, sem bump e sem deploy** (linha no `work_in_progress.md`). É o bug do badge
"Erro" que continuava depois de um retry que deu certo. O dashboard agora só conta o ERROR que ainda
é a última execução da etapa. O langextract trata `Connection reset by peer` como falha que ganha
nova tentativa (503). `metadata.extraction` perde o erro antigo quando começa uma nova tentativa. O
modal numera as tentativas pela ordem na etapa e mostra o erro superado como "tentativa anterior".
Entra na próxima versão (0.0.20), junto com o que mais vier.

**AR-72 também feito em `dev`**: `/ready` do core checa o banco, e o do backend-ocr checa os motores
padrão. Detalhes no `work_in_progress.md`. **`DEPLOYMENT_ENVIRONMENT` no repo k8s:** branch
`chore/docuparser-deployment-environment` (`2907ef1`, a partir de `origin/main`, sem push) põe
`hml`/`prod` no `docuparser-config`. Os valores não abrem endpoint sem token (só
development/dev/local/test abrem). O tracing deixa de marcar `deployment.environment=development`.
O `envFrom` só lê no start do pod, então vale mergear antes do deploy da 0.0.20, que reinicia tudo. O resto do plano abaixo não muda:
terminar o smoke de hml (passos 3 e 5), `staging`→`main` e AR-74b.

## Estado anterior (33ª e 34ª sessões)

**0.0.19 com deploy em hml (PR #92, `staging` @ `74cfd3f9c4`), sem checagem no cluster ainda.
Prod segue na 0.0.18.** Próximo passo: checar o hml e fazer o smoke das ARs da 0.0.19. Cada
`kubectl` quem roda é o usuário, que cola o resultado; ação que mude o cluster só com confirmação.

- Testes do front atualizados (`ac0ed21f25`): Frontend CI verde de novo (228 passed).
- Versão 0.0.19 (`8178953aac`). O push em `dev` não dispara o Backend CI quando só a raiz muda;
  o PR #92 rodou Backend + Frontend CI verdes, e o CI de `staging` (46717995066) fez os 4 deploys.
- Repo k8s: 4 commits do CI Bot com a 0.0.19 em hml (`4105040`..`2c5cb04`), inclusive os
  CronJobs e o worker. Nada no k8s precisou entrar antes.
- Front: Cloudflare Pages (fora deste pipeline). O usuário publicou o front da 0.0.19.

**Smoke de hml em 2026-12-02 (34ª sessão), parcial.** Passaram os passos 1, 2, 4 e 10: pods e CronJobs na 0.0.19,
ArgoCD Synced, sem ERROR de startup, upload `synced:201` sem marcador, duplicado 409 sem job novo,
replay com `errors=0`. Os 3 replays com Error de 30/11 vieram do deploy (`Unknown command`), já
esperado. Na sequência passaram também o 7 (escaneado de 1 página com `text_chars_total 0` → `scanned_image` → OpenRouter
em modo imagem, 10 s), o 8 (`skipped_no_schema` nos dois jobs) e o 9 (faixa azul e botão escondido com o job
na fila). O 6 não ocorreu: sem 429 nem página perdida. Pendentes: o 3 (o daemon de e-mail ainda não roda em
hml) e o 5 (falta um escaneado de 16+ páginas). Ajuste pequeno de tela: no modal, toda nova tentativa manual
aparece como "tentativa 1", porque o número é o `attempts` do job, e cada retry cria um job novo. O usuário vai passar os testes para a equipe de testers, pelo roteiro em Claude Docs
(https://claude.ai/artifact/AjZ28PWr53fjqaBRPkhBxt). Bug novo, ainda sem AR: o badge "Erro" fica
preso depois de um retry que deu certo (nota `features/Pendente - badge Erro preso após retry que deu certo`).
No pod, o `manage.py` roda com `uv run --frozen python manage.py ...`.
**Checagem de antes do merge do AR-74b, feita em 2026-12-02:** o traefik roda em `kube-system` sem hostNetwork.
Só os ConfigMaps `docuparser/docuparser-config` e `docuparser-hml/docuparser-config` citam core ou com, e nenhum
deployment ou CronJob de outro namespace os cita. Para o merge, falta só a ordem combinada: smoke de hml →
`staging`→`main` → smoke de prod → rebase dos dois branches sobre o `main` e PRs (hml, depois prod). Se o
daemon de e-mail subir fora do namespace do docuparser, a policy precisa liberar o namespace dele.

### Roteiro do smoke de hml da 0.0.19 (namespace `docuparser-hml`)
1. Pods Ready em 0.0.19 sem restart; sync do ArgoCD feito; sem ERROR de startup no com (AR-94)
   e no core.
2. **AR-62 + AR-96, upload manual:** chega a VALIDATION_PENDING; no com,
   `document_received_core_synced`, sem `pending-core-sync.json`; o original gravado pelo core.
3. **AR-96, e-mail com anexo:** o mesmo, sem marcador e sem 400 de `X-Tenant`.
4. **AR-62, duplicado:** reenviar o mesmo arquivo → 409, sem job novo e sem objeto órfão.
5. **AR-88:** escaneado de 16+ páginas → 422 e OCR_FAILED na 1ª tentativa; um de ~15 páginas
   termina antes de 300 s.
6. **AR-89/95:** log do ocr com `openrouter_retry` se houver 429; num escaneado com página
   perdida, `openrouter_ocr_incomplete` no ocr, `ocr_text_incomplete` no core e o aviso âmbar
   (`OcrIncompleteAlert`) no painel de validação.
7. **AR-92:** PDF sem camada de texto é tratado como `scanned_image` (vai ao OCR de visão).
8. **AR-90:** documento sem schema → caixa "Sem extração" e `payload->>'outcome' = 'skipped_no_schema'`.
9. **AR-91:** retry de extração → faixa de nova tentativa no modal enquanto o job está queued/running.
10. CronJob do replay `Complete` com `errors=0`.

Depois do smoke de hml: PR `staging` → `main` (prod recebe a 0.0.19), as mesmas checagens em
prod, incluindo o smoke de prod da 0.0.18 (roteiro da 28ª). Depois, o AR-74b (checagem no cluster
antes do merge) e o teste de modelo de visão. O AR-93 continua fora desta revisão.

## Estado anterior (32ª sessão), mantido como histórico

**AR-95, AR-92, AR-96 e AR-62 commitados em `dev`, sem bump e sem deploy. AR-74b em branches
locais do repo k8s.** Tudo entra na 0.0.19 com AR-88/89/90/91/94.

- **AR-95 (front):** `OcrIncompleteAlert` no painel de validação mostra as páginas não lidas e as
  lidas em parte, a partir de `ocr_metadata.completeness`. 7 testes novos.
- **Front CI verde de novo (33ª sessão):** as 15 falhas antigas eram testes desatualizados, não
  bug. `flows.test.tsx` e `pagination.test.tsx` abriam em `/`, que virou a Visão Geral sem
  sidebar, e agora abrem na rota da tela (`navPath`). Em `registry-screens.test.tsx`, a
  sincronização com propostas leva direto a `/registry-import` (`77e070400c`), e não mostra mais
  o link "Revisar N propostas". Resultado: 228 passed, typecheck limpo e lint com 0 erros.
- **AR-92 (ocr):** sem camada de texto (`text_chars_total < 40`), o PDF vira `scanned_image` em vez
  de cair no `digital_pdf` padrão. ocr 60 passed + 4 skipped.
- **AR-74b (k8s):** `chore/docuparser-core-com-netpol-{hml,prod}`. Antes do merge, o usuário confere
  no cluster que nenhum outro namespace chama core/com; depois do sync, smoke de UI, upload e CronJobs.
- **AR-96 (feito, commitado):** o com só manda `X-Tenant` quando há `tenant_slug`
  (`backend-com/services/document_ingest.py:253`), e só o upload manual preenche. O core exige o
  header com token interno (`tenants/middleware.py:85`). E-mail, IMAP e WhatsApp devem tomar 400,
  gravar o marcador e entrar só pelo replay (5 a 15 min). Corrigido: `X-Tenant = tenant_slug or tenant_id`.
  No smoke de hml: e-mail com anexo gera `document_received_core_synced`, sem marcador.
- **AR-62 (feito, opção (a)):** o com manda evento + bytes em multipart para
  `events/document-upload`; o core grava o original, confere sha256/tamanho/tenant e cria Document +
  job, apagando o objeto no 409 ou erro. `document_id` repetido → 200. O com só grava no storage
  quando o core não recebe (marcador + replay seguem) ou sem URL do core. Timeout novo de 60 s
  (`DOCUPARSE_CORE_UPLOAD_TIMEOUT_SECONDS`). **No deploy, o core vai antes ou junto do com.**
  No smoke de hml: upload e e-mail sem `pending-core-sync.json`, original gravado pelo core.

Pendências: smokes (prod 0.0.18; hml da 0.0.19 com AR-88..96 e AR-62), merge do AR-74b depois da
checagem no cluster, teste de modelo de visão. O AR-93
continua fora desta revisão.

## Estado anterior (31ª sessão), mantido como histórico

**AR-89 feito em `dev`, sem bump e sem deploy.** Entra no próximo deploy (0.0.19), junto com
AR-88, AR-94 e AR-90/91. Os smokes continuam pendentes: o de prod da 0.0.18 (roteiro na seção
da 28ª) e o de hml das ARs novas, depois do deploy.

- **AR-89, no ocr:** retry por chamada ao OpenRouter para 429, 5xx de gateway, erro no corpo 200
  e erro de conexão. São 3 tentativas, com backoff ou o `Retry-After`, e nenhum retry passa de
  `OCR_DOCUMENT_BUDGET_SECONDS` (270 s desde a chegada do pedido). Depois disso, a página vai
  para o modelo de fallback. A página que falha mesmo assim entra em
  `ocr_completeness.pages_failed` (truncada em `pages_truncated`).
- **No core:** o resumo fica em `ocr.completeness` no JSON do texto bruto, e portanto no
  `ocr_metadata` da API, mais o WARNING `ocr_text_incomplete`. O status não muda.
- **Atenção:** em hml e prod, `OPENROUTER_MODEL` e `OPENROUTER_FALLBACK_MODEL` são o mesmo qwen.
  A troca de modelo depois dos retries não acontece lá. Escolher outro fallback de visão é
  decisão do usuário (custo e qualidade).
- **Falta:** o front mostrar o aviso de texto incompleto, que pode virar uma AR nova.
- Testes: ocr 58 + 4 skipped (15 novos em `test_openrouter_retry.py`), suíte completa do core
  com 786 passed (`test_process_ocr_stores_incomplete_text_marker` novo).
- **Para validar no smoke de hml:** o log do ocr com `openrouter_retry ... status=429`. Num
  escaneado com página perdida, `openrouter_ocr_incomplete` no ocr e `ocr_text_incomplete` no
  core, e `ocr_metadata.completeness` no detalhe do documento.

- **Teste de modelo de visão (a fazer, pedido do usuário):** o qwen2.5-vl-72b tem um único
  provedor no OpenRouter (Parasail). O script `backend-ocr/scripts/compare_ocr_models.py` compara
  candidatos com o prompt de produção (`--dry-run` não gasta créditos). Candidatos e critérios
  na nota `features/Pendente - testar modelo de visão alternativo para o OCR`. Depois do teste,
  trocar `OPENROUTER_FALLBACK_MODEL` no config-map de hml e prod.

Pendências: AR-74b, AR-92, AR-62, aviso no front do AR-89, teste de modelo de visão. O AR-93
continua fora desta revisão.

## Estado anterior (30ª sessão), mantido como histórico

**AR-88 (opção 1) e AR-94 feitos em `dev`, sem bump e sem deploy.** Junto com AR-90/91
(`e41fe1f3b`), tudo isso entra no próximo deploy (0.0.19). Os smokes continuam pendentes: o de
prod da 0.0.18 (roteiro na seção da 28ª) e o de hml das ARs novas, depois do deploy.

- **AR-88:** padrão de `OCR_MAX_SCANNED_PAGES` 30 → 15 (o k8s não define a chave, então vale
  em hml e prod). Timeout do core no OCR em `DOCUPARSE_OCR_TIMEOUT_SECONDS` (padrão 300; só
  subir junto com o drain de 330 s). OCR assíncrono fica para depois.
- **AR-94:** o com sem `DOCUPARSE_INTERNAL_SERVICE_TOKEN` responde 503 fora de dev/local/test
  (ERROR no startup e por request). Compose (`development`) e CI (`test`) já definem o ambiente;
  hml/prod têm o token no secret.
- Testes: ocr 43 + 4 skipped, com 65, suíte completa do core com 785 passed
  (`test_ocr_client` com 2 novos). Rodando com o `run_script.sh`, 9 testes do com falham também sem estas
  mudanças: o `.env` local interfere (token e diretórios); com ambiente limpo passam.
- **Para validar no smoke de hml:** escaneado de 16+ páginas → 422 e OCR_FAILED na 1ª
  tentativa; um de ~15 páginas termina antes dos 300 s.

Pendências: AR-74b, AR-89, AR-92, AR-62. O AR-93 continua fora desta revisão.

## Estado anterior (29ª sessão), mantido como histórico

**AR-90 e AR-91 commitados direto em `dev` (`e41fe1f3b`), sem bump e sem deploy.** A 0.0.18 continua no ar em
hml e prod. Os smokes ainda estão pendentes: o de prod (roteiro abaixo) e o de hml destas duas
ARs, que vem depois do próximo deploy. O usuário quis codificar antes de fazer qualquer smoke.

- **AR-90:** a extração que termina sem chamar o LLM continua `done` no job (sem migration, escolha
  do usuário), mas grava `payload.outcome` (`skipped_no_schema`, `skipped_no_text`,
  `skipped_unreadable_text`, `skipped_disabled`). O pipeline mostra a etapa como `SKIPPED`, e o
  front mostra a caixa Ingestão âmbar ("Sem extração"), clicável, com o motivo e "Tentar extração
  de novo". O caminho do outcome: `auto_extract_after_ocr` → payload do TaskExecution →
  `StepResult.outcome` → `Outcome.outcome` → `_finalize`.
- **AR-91:** o pipeline expõe `active_job` em `ocr`/`extraction`. Com um job ativo, a Ingestão fica
  "Em andamento", o poll continua e o modal mostra a faixa de nova tentativa, pinta os erros antigos
  de cinza como "tentativa anterior" e esconde o retry. O cabeçalho mostra o nome e o id do documento.
- Testes: suíte completa do core com 783 passed e o módulo processes do front com 37 passed.
  `test_dashboard_reflects_full_pipeline_and_can_retry` ganhou um schema, porque afirmava `OK`
  numa extração sem schema.
- **Para validar no próximo smoke de hml:** um documento sem schema (livro digital) termina com a
  caixa "Sem extração" e o job com `payload->>'outcome' = 'skipped_no_schema'`; num retry de
  extração, o modal mostra a faixa enquanto o job está queued/running.

Pendências fora do smoke: AR-74b, AR-88, AR-89, AR-92, AR-62 e AR-94. O AR-93 continua fora
desta revisão.

## Estado anterior (28ª sessão), mantido como histórico

**0.0.18 no ar em hml e prod (28ª sessão), com o ocr e o langextract em `enforce` e a
NetworkPolicy interna (AR-74) ativa nos dois ambientes.** Passos 1 a 7 do plano da 27ª feitos e
checados. **Próximo passo: o smoke de prod das ARs (passo 8).** Cada ação que mude o cluster
(scale, mudar env, `kubectl exec` que escreva) só com a confirmação do usuário, e ele roda o
`kubectl` e cola o resultado.

Como foi:
- `dev`: bump `051993fda` (Backend CI 46478053971 verde). `staging` pelo PR #91 (`6bc76dd03d`, CI
  46489098404). `main` por fast-forward para o mesmo commit (CI 46504171354). Os dois CIs não
  rodaram juntos.
- Repo k8s (`origin/main` = `fa3d197`): #9 `warn` (`1944e1c`) e #10 CronJob do replay (`725acab`)
  antes do build; os commits do CI Bot com a 0.0.18 (4 em hml, depois os de prod); #11 `enforce`
  (`7599270`); #12 netpol hml (`eb9e117`); #13 netpol prod (`fa3d197`). Todas as branches
  `chore/docuparser-*` da 27ª estão mergeadas.
- hml e prod: pods Ready em 0.0.18 sem restart; upload até VALIDATION_PENDING; lista de engines
  carrega; CronJob do replay `Complete` com `errors=0` (os jobs anteriores falharam na 0.0.17 com
  `Unknown command: 'replay_pending_ingest'`, esperado, e ficam no histórico do CronJob).
- `internal_token_missing`: **zero** nos dois ambientes, também durante o drain. O worker 0.0.17
  não chamou o ocr nem o langextract enquanto encerrava, então o modo `warn` não chegou a ser
  exercitado. Depois do upload, nenhum 401 nem `PermanentServiceError` no core e no worker.
- `enforce`: `printenv DOCUPARSE_INTERNAL_TOKEN_MODE` = `enforce` nos pods do ocr e do langextract
  em hml e prod; upload processa depois do restart. Em hml o primeiro restart veio antes do sync
  do ArgoCD e subiu em `warn`; foi refeito depois do sync.
- NetworkPolicy: core → ocr `/health` 200; com → ocr `Connection refused` imediato (o kube-router
  do k3s **rejeita**, não descarta). Isso confirma que o k3s não roda com
  `--disable-network-policy`. Probes passam e o upload processa nos dois ambientes.

### Roteiro do smoke de prod (passo 8, namespace `docuparser`)
Também cobre o que faltou da 0.0.17 em prod (upload até VALIDATION_PENDING e duplicado).
1. **Duplicado:** reenviar o mesmo arquivo → 409, sem job novo.
2. **AR-68:** no log do com, `document_received_core_synced ... elapsed_ms=` (INFO aparece); numa
   extração, o langextract loga com `document_id`.
3. **AR-60/61 (roteiro da 25ª):** com o core fora por um instante (por exemplo
   `kubectl -n docuparser scale deploy/docuparser-core --replicas=0`, upload pela API do com,
   `--replicas=1`; **ação no cluster, pedir confirmação**), conferir:
   - no com: `document_received_core_sync_failed ... attempt=3/3` e o upload respondendo;
   - no MinIO: `documents/{slug}/{id}/pending-core-sync.json`;
   - de 5 a 15 min depois: `replay_pending_ingest_marker ... outcome=imported` no job do CronJob
     `docuparser-core-replay-pending`, o documento criado e o marcador apagado.
   O upload com o core fora precisa ir direto ao com (a UI passa pelo core). Alternativa sem
   derrubar o core: apontar `BACKEND_CORE_DOCUMENT_RECEIVED_URL` para uma URL errada e reiniciar o
   com (também ação no cluster).
4. **AR-63:** upload manual no com com `Authorization: Bearer aaa.bbb.ccc` → 401.
5. **AR-64:** do pod do core, `GET http://docuparser-ocr:8080/api/v1/engines` sem header → 401, e
   com `Bearer errado` → 401 (o core passa pela NetworkPolicy). A UI listando engines já prova o
   caminho com o token certo.
6. **AR-74:** já checado na 28ª; repetir só o teste negativo do com se algo mudar.

Pendências fora do smoke: AR-74b (policy do core e do com), AR-88..92, AR-62, AR-94. O AR-93
(`/api/v1/email/messages`) fica fora desta revisão.

---

## Estado anterior (27ª sessão), mantido como histórico

**AR-64 feito (27ª sessão)**, commit `e879a7aea` direto em `dev`, com o desenho aprovado na
mesma sessão. Nada foi para o cluster, e a versão segue 0.0.17 no código. **Próximo passo: bump
para 0.0.18 e deploy** (cada push, merge, restart ou `kubectl` com confirmação do usuário),
depois o smoke de prod de todas as ARs.

O que mudou:
- `shared/docuparse_auth/internal_token.py`: `check_internal_bearer` com as regras do AR-02 e
  `hmac.compare_digest`. O core e o com **não** migraram para ele.
- backend-ocr (`/api/v1/process`, `/api/v1/engines`) e langextract (`/api/v1/extract`) exigem
  `Bearer DOCUPARSE_INTERNAL_SERVICE_TOKEN` (`api/internal_auth.py` em cada um). `/health`,
  `/ready` e `/` ficam abertos.
- Token ausente fora de dev → 503 (mais um ERROR no startup). Bearer errado → 401 sempre. Sem
  header: 401 em `enforce` (padrão), passa com WARNING `internal_token_missing` em `warn`
  (`DOCUPARSE_INTERNAL_TOKEN_MODE`).
- O core manda o header nas três chamadas (`service_errors.internal_service_headers`). Sem o header,
  o OCR novo responderia 401, que vira `PermanentServiceError` (documento falha sem retry). É por
  isso que o rollout começa em `warn`: o worker 0.0.17 drena por até 360 s chamando sem token, e
  o ArgoCD não garante a ordem entre o core e o ocr.
- Secret sem mudança: o ocr e o langextract já recebem o token via `envFrom: docuparser-secrets`, e
  o k8s não define `DEPLOYMENT_ENVIRONMENT` (conta como prod, então falha fechado).
- Testes: shared 101, ocr 43 + 3 skipped, langextract 20, core 15 (clientes e tracing) + 117 (testes
  que tocam os clientes).
- Achado A8/AR-94: o com abre sem token em qualquer ambiente. Baixa prioridade, fica para depois.

Repo k8s (todas a partir de `origin/main` = `0bc9ab3`, **sem push**):
| Branch | Commit | Conteúdo |
|---|---|---|
| `chore/docuparser-replay-pending` | `f2f6110` | CronJob do replay (AR-61), já existia |
| `chore/docuparser-ocr-auth-warn` | `d98ede4` | ConfigMap hml+prod: `DOCUPARSE_INTERNAL_TOKEN_MODE: "warn"` |
| `chore/docuparser-ocr-auth-enforce` | `34c1edd` | sobre a warn: `"enforce"` |
| `chore/docuparser-ocr-netpol-hml` | `b2eb625` | `apps/docuparser/hml/network-policy.yaml` |
| `chore/docuparser-ocr-netpol-prod` | `2b91dbb` | `apps/docuparser/prod/network-policy.yaml` |

NetworkPolicy: só pods `app In (docuparser-core, docuparser-core-worker)` entram no ocr (8080) e no
langextract (8091). Core e com ficam para o AR-74b (traefik em `kube-system`,
`app.kubernetes.io/name=traefik`). **Não confirmado:** se o k3s roda sem
`--disable-network-policy` (com o controlador desligado a policy não faz nada) e se as probes do
kubelet passam (o kube-router costuma liberar o tráfego do próprio nó).

### Plano de deploy da 0.0.18
1. Bump `version` para 0.0.18 no `pyproject.toml` e no `uv.lock` da raiz, commit em `dev`.
2. Push de `dev` e Backend CI verde.
3. Push e merge no repo k8s **antes** do build, um por vez: `chore/docuparser-ocr-auth-warn` (a
   0.0.17 ignora a chave; a ConfigMap tem que estar em `warn` antes do ocr 0.0.18 subir) e
   `chore/docuparser-replay-pending` (o CronJob falha com a 0.0.17 até o sed do CI trocar a tag,
   como no AR-35). Conferir no ArgoCD que a ConfigMap tem `warn`.
4. PR `dev` → `staging`, CI inteiro (hml recebe a 0.0.18). Em hml:
   - pods Ready em 0.0.18;
   - `internal_token_missing` nos logs do ocr e do langextract só enquanto o worker velho drena, e
     depois nenhum;
   - um upload chega a VALIDATION_PENDING, e `/api/ocr/engines` responde;
   - o CronJob do replay roda.
5. PR `staging` → `main`, CI inteiro (prod recebe a 0.0.18). As mesmas checagens em prod.
6. Merge de `chore/docuparser-ocr-auth-enforce` (vale para hml e prod, mas só tem efeito depois do
   restart). `kubectl rollout restart deploy/docuparser-ocr deploy/docuparser-langextract`, primeiro
   em `docuparser-hml`, depois em `docuparser`. Em cada um: upload processa, e nenhum 401 nos
   logs do core e do worker. Rollback: voltar a ConfigMap para `warn` e reiniciar.
7. Merge de `chore/docuparser-ocr-netpol-hml`. Conferir:
   - o ocr e o langextract seguem Ready (probes);
   - um upload processa;
   - teste negativo: do pod do com, uma chamada ao `/health` do ocr deve dar timeout. Se responder,
     o controlador de policy está desligado: anotar e seguir.

   Depois disso, `chore/docuparser-ocr-netpol-prod`, com as mesmas checagens. Rollback: reverter o
   merge (ou `kubectl delete networkpolicy`).
8. Smoke de prod de todas as ARs (68, 60, 61, 63, 64), incluindo o roteiro do AR-60/61 da 25ª
   sessão.

---

## Estado anterior (26ª sessão), mantido como histórico

**AR-63 feito (26ª sessão)**, commit `63291951f` direto em `dev`, com o desenho aprovado na
mesma sessão. Nada foi para o cluster; versão segue 0.0.17 no código (bump para 0.0.18 depois
do AR-64, antes do deploy). O CronJob do replay continua em `chore/docuparser-replay-pending`
no repo k8s (`f2f6110`, sem push).
- Saíram do `backend-com/api/app.py`: `_bearer`, `_auth`, `_validate_internal_service_token`
  (aceitava qualquer token com 3 segmentos) e os imports `Security`, `HTTPBearer`,
  `HTTPAuthorizationCredentials`. Nenhuma rota os usava; comportamento igual.
- Teste novo em `test_manual_upload_accepts_user_jwt_and_rejects_invalid`: `Bearer aaa.bbb.ccc`
  → 401. com: 58 passed (`uv run --frozen pytest -q`).
- k8s/ConfigMap/secrets sem mudança: `DOCUPARSE_INTERNAL_SERVICE_TOKEN`, `SECRET_KEY` e
  `JWT_ALGORITHM` seguem em uso por `_authenticate_caller` e pelas chamadas de saída.
- **Achado novo A7 / AR-93:** `POST /api/v1/email/messages` não tem autenticação, o ingress do com
  publica `/` e nenhum código chama a rota. **Decisão do usuário: fica fora desta revisão.** A
  ingestão por e-mail está só em parte implementada e vai ganhar um plano novo e separado. Não
  mexer nela nas ARs restantes.

**Próximo passo: AR-64** (autenticação por token interno nas rotas do backend-ocr, A3, mais
NetworkPolicy, AR-74). Propor o desenho antes de implementar. Depois: bump para 0.0.18, push e
deploy (cada passo com confirmação do usuário), e o smoke de prod.

---

## Estado anterior (25ª sessão), mantido como histórico


**AR-60 e AR-61 feitos (25ª sessão)**, commits direto em `dev`, com o desenho aprovado na 24ª.
Nada foi para o cluster, e a versão continua 0.0.17 no código (o bump para 0.0.18 vem depois do
AR-63 e do AR-64, antes do deploy).
- `fe8503e1b` **AR-60 (com):** retry do aviso ao core só para as falhas rápidas (conexão
  recusada/resetada, DNS, HTTP 502/503/504), até 3 tentativas com esperas de 0,5 s e 1,5 s e o
  mesmo payload. Timeout e 4xx não repetem. Se a última tentativa der `timeout`/`failed`, o com
  grava `documents/{slug}/{id}/pending-core-sync.json`. Se a gravação falhar, sai um ERROR
  `document_pending_core_sync_marker_failed`, e o upload responde como antes.
- **AR-61 (core):** `ingest_document_received` (`documents/services/document_received.py`) é o
  corpo da view `document-received`; comando `replay_pending_ingest`; `reconcile_storage`
  storage-to-db só em `documents/{slug do tenant atual}/`, e objeto com marcador nunca é órfão.
- **k8s:** commit `f2f6110` na branch `chore/docuparser-replay-pending` (a partir de
  `origin/main`, **sem push**): `apps/docuparser/{hml,prod}/docuparser-core/replay-pending-cronjob.yaml`,
  `*/10`, `--older-than-minutes 5`, mesmo molde do sweeper, mais `docuparser-events-config` (como
  o pod web). **Mergear só depois do push de `dev` e do build da 0.0.18**: a 0.0.17 não tem o
  comando, e o sed do CI troca a tag de todos os YAMLs de `docuparser-core/`.
- Testes: com 58 (`uv run --frozen pytest -q`), shared 81, core `test_replay_pending_ingest` (8)
  e `test_document_delete_cleanup` (8, 3 novos) ok; jobqueue `test_enqueue` ok. Suíte documents +
  jobqueue: 422 passed (11 min).
- No smoke da 0.0.18: derrubar o core por um instante (ou apontar o com para uma URL errada) num
  upload e conferir o marcador no MinIO, `document_received_core_sync_failed ... attempt=3/3` no
  com e, depois de 5 a 15 min, o documento criado pelo CronJob (`replay_pending_ingest_marker
  ... outcome=imported`).

Próximo passo na época: AR-63 (feito na 26ª).

---

## Estado anterior (24ª sessão), mantido como histórico

**0.0.17 no ar em hml e prod** (promovida pelo usuário; `origin/main` = `18ce17b0e`, CI Bot com
"Updating the image tag: 0.0.17" nas pastas `hml/` e `prod/`). **Smoke só em hml** (relatório do
Claude do host, doc "Smoke DocuParser 0.0.17 — hml"): pods e imagens ok; 31 páginas → 422, job
`failed` 1/5, OCR_FAILED, sem restart; "Tentar extração de novo" → 202 e job `done` em 60 s;
duplicado → 409, XLEN 159 → 159; drain de 111 s sem `thread_dead`; job 7 `failed` 5/5
(`TransientServiceError`). Durações: OCR digital 0,4 s; extração 55–60 s; OCR escaneado de 7
páginas 113 s (pico 708Mi); 23 páginas: o core desistiu aos 300 s, o OCR terminou em 383 s
(pico 961Mi, 63% do limit). **Falta smoke de prod** (pods/imagens, upload até
VALIDATION_PENDING, duplicado).

Achados do smoke registrados como **AR-88..92** no `work_in_progress.md` (timeout do core <
OCR de escaneado acima de ~17 páginas; 429 do OpenRouter sem retry por página; extração `done`
sem schema; UX do modal de retry; classificador). A chave HMAC de 22 bytes do com é secret:
fica com o usuário.

**AR-68 feito (24ª sessão)**, commit direto em `dev`, desenho aprovado com as recomendações:
- Causa: com e langextract não configuravam logging; o INFO sumia e o WARNING saía pelo
  handler de último recurso, sem o `extra`. Agora `configure_service_logging()`
  (`shared/docuparse_observability`, nível em `DOCUPARSE_LOG_LEVEL`) no `api/app.py` dos dois.
- `DOCUPARSE_CORE_SYNC_TIMEOUT_SECONDS` (padrão 15 s) no aviso com → core;
  `core_sync_status=timeout` separado de `failed`; erro, `http_status` e `elapsed_ms` no texto
  do log; INFO `document_received_core_synced` com `elapsed_ms` no sucesso.
- Core manda `metadata={tenant_id: schema_name, document_id}` no `/extract`; langextract loga
  `document_id`; `fields_produced` (valores extraídos) foi para DEBUG.
- Sem migration, sem mudança no k8s. No próximo smoke: conferir que o com loga
  `document_received_core_synced` com `elapsed_ms` (mede o handler do core) e que o
  langextract loga `tenant=tenant_<slug>`.

**Próximo passo: implementar AR-60 e AR-61** (D-03a). O desenho **já foi aprovado** pelo
usuário nesta sessão, com as recomendações: está no tasks.md, logo abaixo do AR-61. Não
reabrir as decisões; só levantar ponto novo se o código contrariar o desenho. Depois AR-63 e
AR-64, uma por vez, com o desenho aprovado antes de implementar.

Decisões do usuário para o resto do lote:
- **Smoke de prod da 0.0.17 só quando todas as ARs (68, 60, 61, 63, 64) estiverem prontas**, junto
  com o deploy da 0.0.18.
- O deploy seguinte precisa de bump para **0.0.18** no `pyproject.toml` e no `uv.lock` da raiz.
- Uma sessão por AR (ou par de ARs) para não acumular contexto.

---

## Estado anterior (23ª sessão), mantido como histórico

**Quatro ARs do smoke feitos em `dev`, versão 0.0.17, nada no cluster.** Cada um teve o desenho
aprovado pelo usuário antes de implementar. Commits (direto em `dev`):
- `6b71f0b93` **AR-37**: OCR por imagem renderiza uma página por vez
  (`backend-ocr/infrastructure/pdf_pages.py`), e um PDF acima de `OCR_MAX_SCANNED_PAGES` (padrão
  30) recebe 422 sem renderizar. O core trata o 422 como permanente, e o documento vai para
  OCR_FAILED na 1ª tentativa. k8s sem mudança: medir com `kubectl top` depois do deploy e só então
  rever o limit de 1536Mi.
- `e59c580f2` **AR-38**: durante o drain, a liveness do worker é gravada sem olhar as threads.
  Log novo `jobqueue_job_started`.
- `e4cdb6410` **AR-39**: `DOCUPARSE_EXTRACTION_TIMEOUT_SECONDS` (padrão 300, antes 120 fixos) no
  core; botão "Tentar extração de novo" no modal de logs da ingestão (`operations.access`);
  mensagem legível (`shared/utils/errorMessages.ts:describeStepError`) com o erro cru em
  "Detalhes técnicos". O langextract **não** é serial no código (`run_in_threadpool`); a
  concurrency do worker segue 2. Rever com as durações de `jobqueue_job_started`/`finished`.
- `cedc8d883` **AR-66**: o com chama o core antes de publicar `document.received`; num 409, não
  publica e apaga o original.
- `cbb8322de`: formatação do prettier em arquivos do front que estavam fora do padrão.
- `4772bbe04`: versão 0.0.17 no `pyproject.toml` e no `uv.lock` da raiz.
- Em paralelo, outra sessão fez o AR-67 (`36186f02a`, langextract devolve 503/500 quando o LLM
  falha) e registrou o AR-68 e o smoke de prod (parte E) no `work_in_progress.md`.

**Próximo passo: deploy da 0.0.17** (só com a confirmação do usuário em cada passo). Não há
manifest novo, então basta: push de `dev` → Backend CI verde → PR `dev`→`staging` → CI inteiro →
`staging`→`main`. Depois, smoke:
- Upload normal até VALIDATION_PENDING.
- PDF escaneado com mais de 30 páginas → OCR_FAILED na 1ª tentativa, com a mensagem de páginas
  demais no modal.
- `kubectl top` do OCR num PDF escaneado de 20 a 30 páginas.
- Botão "Tentar extração de novo" numa extração `failed`.
- Upload duplicado → 409, e `XLEN document.received` não cresce.
- Drain do worker sem `jobqueue_worker_thread_dead`.

Lembretes: a troca do `LANGEXTRACT_MODEL` no config-map de prod (AR-67) fica com o usuário.
Conferir se o job 7 de hml (OCR do PDF de 170 páginas) terminou `failed`; o prompt da 23ª sessão
pedia isso ao Claude do host, e esta sessão não viu o resultado.

Notas de teste:
- `jobqueue/tests/test_worker.py::ChainingAndRunTests::test_chained_extraction_without_run_name_keeps_an_empty_payload`
  falhou uma vez rodando jobqueue e documents juntos e passou em todas as outras execuções
  (isolado, no arquivo e na suíte jobqueue). Parece depender da ordem.
- No front, 14 testes de `src/__tests__/flows.test.tsx` e `pagination.test.tsx` já falhavam antes
  (não acham o texto "Inbox").
- O hook `frontend-prettier` roda `prettier --write .` em todo o front. O usuário aceita qualquer
  mudança do prettier: commite os arquivos reformatados (preferência no basic-memory).

---

## Estado anterior (22ª sessão), mantido como histórico

**Deploy da fase 2 feito (22ª sessão), em hml E prod, versão 0.0.16.** Prod entrou junto por
decisão do usuário (ainda sem usuários). Hoje `dev` = `staging` = `main` = `0b6d2051e`
(bump para 0.0.16). Rollback: a imagem 0.0.15 (gerada de `b497651db`) continua no registry;
reverter os 7 merges do repo k8s e repor `:0.0.15` nas linhas `image:` de `hml/` e `prod/`. A
migration do `jobqueue` só adiciona tabela e a 0.0.15 a ignora.

Como foi feito (repetir esta ordem num próximo deploy com manifest novo que use imagem nova):
1. Bump de `version` no `pyproject.toml` **e** no `uv.lock` da raiz. Sem bump, o CI gera a mesma
   tag e sobrescreve a imagem antiga no registry (perde o rollback).
2. Push de `dev`, Backend CI verde.
3. PRs do repo k8s mergeados **antes** do build, um por vez: debug-off, core-release,
   events-config, worker-flags-off, probes-resources, sweep-cronjob, core-worker. Os pods novos
   do core e do worker ficam em `Init:CrashLoopBackOff`/`CrashLoopBackOff` com a 0.0.15
   (`exec: "release"`/`"worker"` not found) e os antigos seguem no ar. Não precisa trocar as linhas
   `image:` à mão: o sed do CI (AR-70) troca todas as da pasta do serviço.
4. PR `dev` → `staging`, esperar o CI inteiro; só então `staging` → `main` (os dois CIs fazem push
   no repo k8s e brigariam se rodassem juntos).
5. Backfill `enqueue_pending_documents` por `kubectl exec` no worker, `--dry-run` antes.

Smoke (feito por um Claude no host do cluster, com o usuário no navegador):
- hml: pods Ready em 0.0.16, release com `jobqueue.0001_initial`, sweep rodando a cada 30 min
  (0 presos), `XLEN document.received` = 145, upload → `ocr` → `extraction` →
  `VALIDATION_PENDING` → validação, dedupe por sha256 com 409. Desligamento gracioso
  (`delete pod` durante a extração): drain de 113 s, jobs terminaram, sem `grace_expired`.
  Durabilidade (`delete pod --grace-period=0 --force`): `jobqueue_job_reaped` 124 s depois,
  extração rodou de novo (attempt 2/5) e terminou uma vez só (um único 200 no langextract).
- prod: parte A ok (pods, imagens, release, sweep das 15:30). **Falta o smoke funcional de prod
  (upload até VALIDATION_PENDING)**; `document.received` ainda não existe no Redis de prod
  (nenhum upload desde o deploy).
- `kubectl top` (sem carga → com carga, hml): core 192→250Mi, worker 138→156Mi, com 72→103Mi,
  langextract 67Mi, ocr 124Mi e estoura 1536Mi num PDF escaneado de 170 páginas. CPU 1–26m.

Achados do smoke, já no `work_in_progress.md`: AR-37 (OCR OOM com PDF escaneado grande vira
poison pill), AR-38 (liveness do worker no drain; não duplica, o heartbeat do banco continua),
AR-39 (langextract serial + `ReadTimeout` permanente com concurrency=2) e AR-66 (com publica
evento antes do 409). Notas que **não** são bug: `jobqueue_reaper_pass` só loga quando age;
`jobqueue_table_missing` no boot do worker é corrida com o initContainer e passa sozinho; o
`migrate_schemas` marca `jobqueue.0001` no tenant, mas a tabela só existe no public (o app está
só em SHARED_APPS). Fora do DocuParser: o nó `condor2710` tem
`fs.inotify.max_user_instances=128` e o `kubectl logs -f` falha com "too many open files"
(o usuário sobe para 1024 no host).

Pendente operacional: em hml o job 7 (`ocr` do PDF de 170 páginas, doc 5c6671d6) estava em
attempt 4/5, com a última tentativa por volta das 16:13 UTC de 2026-11-28. Ela derruba o OCR
de hml mais uma vez, e depois o job vai para `failed`. Conferir se terminou assim.

---

Estado anterior (21ª sessão), mantido como histórico:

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

(Mergeadas no main do repo k8s em 2026-11-28, 22ª sessão.) Eram pendentes no repo k8s: `chore/docuparser-debug-off` @ ceebf26 (AR-03),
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
1. ~~**Deploy final em hml**~~ **feito em 2026-11-28 (22ª sessão), em hml e prod; ver o topo desta seção.** Falta o smoke funcional de prod e os AR-37/38/39/66. Texto original:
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
