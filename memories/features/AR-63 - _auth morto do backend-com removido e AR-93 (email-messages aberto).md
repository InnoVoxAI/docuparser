---
title: AR-63 - _auth morto do backend-com removido e AR-93 (email-messages aberto)
type: note
permalink: docuparser/features/ar-63-auth-morto-do-backend-com-removido-e-ar-93-email-messages-aberto
tags:
- architecture-review
- backend-com
- auth
- security
---

# AR-63 - _auth morto do backend-com removido e AR-93 (email-messages aberto)

26ª sessão da revisão de arquitetura (2026-11-30). Commit `63291951f` direto em `dev`; falta
o deploy 0.0.18 (o bump vem depois do AR-64).

## AR-63 (achado A5)

- [feito] Saíram de `backend-com/api/app.py`: `_bearer`, `_auth`, `_validate_internal_service_token` e os imports `Security`, `HTTPBearer`, `HTTPAuthorizationCredentials` #backend-com
- [motivo] `_validate_internal_service_token` aceitava qualquer token com 3 segmentos (forma de JWT) sem verificar assinatura; nenhuma rota usava `_auth`, mas ligá-lo abriria um furo
- [fato] A autenticação real das rotas do com é `_authenticate_caller`: token interno (`hmac.compare_digest`) ou JWT do usuário com assinatura `SECRET_KEY` e `token_type=access`; os webhooks validam `X-Docuparse-Signature` #auth
- [teste] `Bearer aaa.bbb.ccc` → 401 no upload manual (`test_manual_upload_accepts_user_jwt_and_rejects_invalid`); com 58 passed com `uv run --frozen pytest -q`
- [fato] Nada muda no k8s: `DOCUPARSE_INTERNAL_SERVICE_TOKEN`, `SECRET_KEY` e `JWT_ALGORITHM` continuam em uso

## AR-93 (achado A7), fora da revisão

- [bug] `POST /api/v1/email/messages` não tem autenticação, e o ingress do com publica `/`: qualquer um na internet ingere documentos em qualquer `tenant_id` (hml e prod) #security
- [fato] Nenhum código chama a rota: o polling IMAP chama `process_email_attachments` no mesmo processo; a URL só aparece como padrão de `EmailSettings.webhook_url` (core/frontend), guardada e nunca usada
- [decisão] O usuário tirou o AR-93 da revisão de arquitetura: a ingestão por e-mail está implementada só em parte e vai ganhar um plano novo e próprio. Opções em aberto: exigir só o token interno, ou remover a rota (e o padrão de `webhook_url`, que tem migration já rodada; perguntar antes)

## Relações

- part_of [[Revisão de arquitetura 2026-11]]
- follows [[AR-60 e AR-61 - retry do aviso com-core e replay de pendências]]
- relates_to [[AR-02 - token interno falha fechado fora de dev]]
- relates_to [[Plano — migrar imap_reader_password/poll_limit/mark_as_read de env para EmailSettings por tenant]] (contexto para o plano novo da ingestão por e-mail)
