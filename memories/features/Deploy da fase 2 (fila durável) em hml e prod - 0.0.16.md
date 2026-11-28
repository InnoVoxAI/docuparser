---
title: Deploy da fase 2 (fila durável) em hml e prod - 0.0.16
type: note
permalink: docuparser/features/deploy-da-fase-2-fila-duravel-em-hml-e-prod-0.0.16
tags:
- deploy
- fila-duravel
- k8s
- revisao-arquitetura
---

# Deploy da fase 2 (fila durável) em hml e prod - 0.0.16

Em 2026-11-28 a fase 2 da revisão de arquitetura (AR-30..36) e os itens de k8s pendentes (AR-03, AR-04, AR-05, AR-10, AR-11, AR-35, AR-70) foram para hml **e prod**. Prod entrou junto por decisão do usuário, porque ainda não tinha usuários. Imagem `0.0.16`, commit `0b6d2051e` (dev = staging = main).

## Observações
- [processo] O bump de `version` no `pyproject.toml` e no `uv.lock` da raiz é obrigatório: o CI dá à imagem o nome da versão, e sem bump sobrescreveria a 0.0.15 no registry e perderia o rollback #deploy
- [processo] Manifests novos que usam a imagem nova: mergear os PRs do repo k8s ANTES do build. O sed do CI (AR-70) troca todas as linhas `image:` da pasta do serviço (initContainer, worker, CronJob); não é preciso trocar a tag à mão #deploy
- [processo] `staging` → `main` só depois que o CI de staging terminar: os dois CIs fazem push no repo k8s #deploy
- [rollback] A 0.0.15 (de `b497651db`) segue no registry. Para voltar, reverter os 7 merges do k8s e repor `:0.0.15` em `hml/` e `prod/`
- [smoke] hml passou: upload → ocr → extraction → VALIDATION_PENDING, dedupe 409 por sha256, sweep a cada 30 min, drain gracioso de 113 s, e kill forçado com requeue pelo reaper 124 s depois, sem extração duplicada
- [pendente] Smoke funcional de prod (upload até VALIDATION_PENDING) não foi feito
- [bug] AR-37: PDF escaneado de 170 páginas estoura o limit de 1536Mi do OCR, e o job vira poison pill até esgotar as 5 tentativas
- [bug] AR-38: no drain, `jobqueue_worker_thread_dead` deixa de atualizar `/tmp/worker-alive`. O heartbeat do banco continua (sem duplicação), mas um drain acima de 90 s corre risco de liveness
- [bug] AR-39: o langextract atende um pedido por vez; com concurrency=2 a segunda extração estoura o read timeout de 120 s, que é permanente por desenho (AR-27)
- [bug] AR-66: o com publica `document.received` e grava no S3 antes do 409 de duplicado
- [nao-bug] `jobqueue_reaper_pass` só loga quando age; `jobqueue_table_missing` no boot do worker é corrida com o initContainer; `jobqueue.0001` aparece aplicada no tenant, mas a tabela só existe no public
- [infra] O nó `condor2710` tem `fs.inotify.max_user_instances=128`, e o `kubectl logs -f` falha com "too many open files"
- [recursos] Com carga em hml: core 250Mi, worker 156Mi, com 103Mi, langextract 67Mi, CPU < 30m

## Relações
- implementa [[Fila durável em Postgres - desenho da fase 2 (AR-30..36)]]
- parte_de [[Revisão de arquitetura 2026-11]]
- relacionado [[AR-04 - gunicorn e modo release no backend-core]]
