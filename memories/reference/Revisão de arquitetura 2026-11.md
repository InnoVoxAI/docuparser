---
title: Revisão de arquitetura 2026-11
type: note
permalink: docuparser/reference/revisao-de-arquitetura-2026-11
tags:
- arquitetura
- revisao
- roadmap
---

## Onde está

`docs/architecture-review-2026-11/`: achados, arquitetura-alvo, roadmap, backlog (AR-xx),
decisões pendentes (D-01..D-07), handoff e work_in_progress. Feita em 2026-11-26 sobre
`dev` @ `36e5fd96`, logo após a remoção do pipeline por eventos. Nenhum código foi alterado.

## Conclusões

- O formato (monólito modular Django + adaptadores sem estado) está certo. Não quebrar o
  core em microserviços nem voltar a usar barramento ou motor de workflow.
- Principal fraqueza: o processamento roda num ThreadPool em memória. Perde trabalho em
  restart, os retries cobram o OCR de novo e não escala além de 1 réplica.
  Recomendação: fila durável em Postgres (D-01).
- S1 de prod: `runserver` e `DEBUG=True` em prod, probes comentadas, CI sem testes de
  backend, `POST /api/ocr/process` sem autenticação, token interno aberto quando ausente,
  entrega com → core de 2 s sem retry.
- Sobra: o langextract como serviço separado (fundir no backend-ocr, D-02; **feito no código em 2026-12-02**, ver [[AR-50..53 - langextract fundido no backend-ocr]]) e o Redis
  servindo só de barramento sem leitor.

Relacionado: [[Remoção do pipeline por eventos e do Camunda]],
[[Bug conhecido: threads de fundo perdem a conexão quando o Postgres reinicia]].

## Implementação (2026-11-27)

AR-01, AR-02, AR-04 (imagem e compose) e AR-20 estão em `dev` (PRs #67, #68, #69, #71). AR-24 (despacho do ERP com `_with_fresh_connection`; o langextract já tinha) está mergeado em `dev` local, sem push. AR-25 (remoção de `start_document_ocr_thread`, `_run_ocr_safely` e imports órfãos em `ocr_processor.py`) está na branch local `chore/ar-25-remove-ocr-thread`, sem PR. O usuário pediu **uma AR-* por sessão**, não fases inteiras. Estado e próximos passos: seção "Próxima sessão" do `handoff.md` e `work_in_progress.md`. Decisões tomadas pelo usuário: D-01 = fila em Postgres, D-02 = fundir o langextract no backend-ocr, D-03 = retry agora e bytes ao core depois, D-06 = ignorar.

Notas: [[AR-01 - rota POST /api/ocr/process removida]], [[AR-02 - token interno falha fechado fora de dev]], [[AR-04 - gunicorn e modo release no backend-core]], [[AR-20 - CI de backend]].

## Atualização (2026-11-27, 5ª sessão)

AR-24, AR-25 (#72), AR-03 no código (#73) e AR-07 (#75, `/admin/` removido) já estão em `dev`. AR-23: o output `SKIP` do job `pre-deploy` em `.github/workflows/ci.yaml` apontava para um step `check_version` que não existe mais e ninguém o lia. A linha foi removida na branch `ci/ar-23-remove-skip-output`, sem efeito no deploy. Falta no repo k8s (perguntar antes): o deploy conjunto de AR-03 e AR-04 (ConfigMap `DEBUG: "False"` e initContainer `release`), que só funciona com uma tag gerada depois desses merges, e o AR-05.

## Atualização (2026-11-27, 6ª sessão)

AR-21 em `ci/ar-21-build-needs-tests`, a partir de `dev` e commitado (o usuário abre o PR). O `ci.yaml` chama o `backend-ci.yaml` via `workflow_call`, e o build e o deploy só rodam com os testes verdes. Em emergência, `workflow_dispatch` com `skip_tests`. AR-23 já em `dev` (#76). Próxima: AR-26. Ver [[AR-21 - build de imagem depende dos testes de backend]].

- [progresso] 2026-11-27: AR-27 (retry classificado) commitado em `fix/ar-27-retry-classificado`. Ver [[Retry classificado no orquestrador (AR-27)]].
- [progresso] 2026-11-27: AR-27 já em `dev` (#79). AR-10 commitado em `chore/ar-10-redis-ocr-langextract` (k8s em `chore/docuparser-events-config`, sem push). Ver [[AR-10 - Redis fora do ocr e do langextract e MAXLEN nas streams]]. Próxima: AR-11.
- [progresso] 2026-11-27: AR-10 já em `dev` (#80). AR-11 sem mudança de código: a tag 0.0.15 (hml e prod) saiu de `main` @ `b497651d`, depois da remoção dos workers (#66), e nada em `dev` lê `DOCUPARSE_*_WORKER_ENABLED`. As flags saíram da ConfigMap em `chore/docuparser-worker-flags-off` @ ac61b87 (repo k8s, sem push), que não depende da tag nova. O merge em sequência com debug-off, core-release e events-config foi simulado sem conflito. Docs em `docs/ar-11-worker-flags`. Não há tags git: a versão da imagem se confere pelo commit do CI Bot no repo k8s contra `git log origin/main`. Próxima: AR-12.
- [progresso] 2026-11-27: AR-11 (docs) já em `dev` (#81). AR-12 em `chore/ar-12-dead-contracts` @ a51fd3ea: saíram os quatro contratos mortos, os scripts fake do shared e a leitura do `RedisStreamEventBus`. O `LocalJsonlEventBus` mantém `consume` como helper de teste. Ver [[AR-12 - Contratos e leitura mortos do barramento de eventos]]. Próxima: AR-13.
- [progresso] 2026-11-27: AR-12 já em `dev` (#82). AR-13 em `chore/ar-13-rename-pyprojects`: os pyprojects que se chamavam `atoms` (ocr, langextract **e core**) agora usam o nome do diretório (`backend-ocr`, `langextract-service`, `backend-core`, padrão do `backend-com`), com descrições corretas. Nada dependia do nome: sem imports, entry points nem `uv run --package`, e os Dockerfiles só fazem `uv sync --frozen`. `uv lock` sem `--upgrade` mudou só o nome. Venvs locais antigos ficam com `atoms` órfão até um `uv sync` (inofensivo). O `pyproject.toml` da raiz (`docuparser`, "Add your description here") fica para o AR-14. Próxima: AR-14.
- [progresso] 2026-11-27 (14ª): AR-14 já em `dev` (#84); fase 1 encerrada. AR-05 e o CronJob do sweeper aguardam PR. Fase 2 detalhada em `tasks.md` (branch `docs/fase-2-fila-duravel`), sem implementar. Ver [[Fila durável em Postgres - desenho da fase 2 (AR-30..36)]]. Próxima: AR-30.
- [progresso] 2026-11-27: AR-05 (código, #88) e o sed da tag do CronJob do sweeper (AR-70, #89) já em `dev`. Falta o repo k8s: `chore/docuparser-probes-resources` (sobre o `core-release`) e `chore/docuparser-sweep-cronjob`, no deploy final. Ver [[AR-05 e AR-70 - probes, resources e CronJob do sweeper]].
- [progresso] 2026-11-30 (26ª): AR-63 em `dev` (`63291951f`), `_auth` morto do com removido. Achado novo A7/AR-93 (`/api/v1/email/messages` aberto à internet) tirado da revisão pelo usuário: vai para um plano próprio de ingestão por e-mail. Próxima: AR-64. Ver [[AR-63 - _auth morto do backend-com removido e AR-93 (email-messages aberto)]].
- [progresso] 2026-11-30 (27ª): AR-64 em `dev` (`e879a7aea`): token interno no backend-ocr e no langextract, com o modo `warn`/`enforce` para o rollout. NetworkPolicy do ocr/langextract (AR-74, metade interna) em branches do k8s sem push. Achado A8/AR-94 (o com abre sem token). Próximo: bump 0.0.18 e deploy na ordem do handoff. Ver [[AR-64 - token interno no backend-ocr e langextract e NetworkPolicy]].
- [progresso] 2026-11-30 (28ª): 0.0.18 no ar em hml e prod (AR-68, 60, 61, 63, 64), ocr e langextract em `enforce`, NetworkPolicy interna (AR-74) ativa e confirmada (kube-router rejeita). Falta o smoke de prod das ARs. Ver [[AR-64 - token interno no backend-ocr e langextract e NetworkPolicy]]
