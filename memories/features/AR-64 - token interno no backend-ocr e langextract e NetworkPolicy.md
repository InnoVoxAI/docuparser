---
title: AR-64 - token interno no backend-ocr e langextract e NetworkPolicy
type: note
permalink: docuparser/features/ar-64-token-interno-no-backend-ocr-e-langextract-e-network-policy
tags:
- architecture-review
- backend-ocr
- langextract
- auth
- security
- k8s
---

# AR-64 - token interno no backend-ocr e langextract e NetworkPolicy

27ª sessão da revisão de arquitetura (2026-11-30). Commit `e879a7aea` direto em `dev`. Falta o
bump para 0.0.18 e o deploy (plano passo a passo em `docs/architecture-review-2026-11/handoff.md`,
seção da 27ª sessão).

## Código (achado A3)

- [feito] `shared/docuparse_auth/internal_token.py`: `check_internal_bearer` com as regras do AR-02 (token ausente fora de dev → NOT_CONFIGURED/503, dev/local/test abre) e `hmac.compare_digest` #auth
- [feito] backend-ocr (`/api/v1/process`, `/api/v1/engines`) e langextract (`/api/v1/extract`) exigem `Bearer DOCUPARSE_INTERNAL_SERVICE_TOKEN` via `api/internal_auth.py`. `/health`, `/ready` e `/` ficam abertos (probes)
- [feito] O core manda o header: `documents/services/service_errors.py:internal_service_headers()` nas três chamadas do `OCRClient`/`LangExtractClient`
- [decisão] `DOCUPARSE_INTERNAL_TOKEN_MODE=warn|enforce` (padrão enforce). `warn` aceita chamada sem header e loga `internal_token_missing`. Bearer errado é sempre 401. Motivo: o 401 vira `PermanentServiceError` no core, o worker 0.0.17 drena por até 360 s sem mandar token, e o ArgoCD não garante a ordem dos rollouts. Também serve para rotacionar o token
- [fato] Só o core chama ocr/langextract (pod web: engines e extração manual; worker: fila). CronJobs, com e frontend não chamam
- [fato] O langextract entrou junto porque o D-02 (fundir no ocr, AR-50) ainda não foi feito. O `internal_auth.py` dele é cópia do do ocr e some com o AR-50
- [teste] conftest do ocr/langextract força `DOCUPARSE_INTERNAL_SERVICE_TOKEN=""` e `DEPLOYMENT_ENVIRONMENT=test` antes do import (o `_load_project_env` do ocr puxaria o token do `.env`)

## k8s (AR-74, metade interna)

- [fato] O ocr e o langextract já recebiam o token via `envFrom: docuparser-secrets`, então o secret não mudou. O k8s não define `DEPLOYMENT_ENVIRONMENT` (conta como prod)
- [feito] Branches sem push, a partir de `origin/main` `0bc9ab3`: `chore/docuparser-ocr-auth-warn` `d98ede4`, `chore/docuparser-ocr-auth-enforce` `34c1edd` (sobre a warn), `chore/docuparser-ocr-netpol-hml` `b2eb625`, `chore/docuparser-ocr-netpol-prod` `2b91dbb`
- [fato] As policies só deixam entrar pods `app In (docuparser-core, docuparser-core-worker)` no ocr (8080) e no langextract (8091)
- [risco] Não confirmado se o k3s roda com o controlador de NetworkPolicy (kube-router) ligado. Verificar com um teste negativo a partir do pod do com
- [pendente] AR-74b: core e com só a partir do traefik (`kube-system`, `app.kubernetes.io/name=traefik`) e do próprio namespace

## Achado novo

- [bug] A8/AR-94: o `_authenticate_caller` do com libera tudo sem `DOCUPARSE_INTERNAL_SERVICE_TOKEN`, em qualquer ambiente (não segue o AR-02). Baixa prioridade, porque hml/prod têm o token

## Relações

- part_of [[Revisão de arquitetura 2026-11]]
- follows [[AR-63 - _auth morto do backend-com removido e AR-93 (email-messages aberto)]]
- relates_to [[AR-02 - token interno falha fechado fora de dev]]
