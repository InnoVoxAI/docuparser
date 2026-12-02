---
title: AR-62 e AR-96 - upload com bytes para o core e X-Tenant nos canais
type: note
permalink: docuparser/features/ar-62-e-ar-96-upload-com-bytes-para-o-core-e-x-tenant-nos-canais
tags:
- architecture-review
- backend-com
- backend-core
- ingestao
---

Feitos na 32ª sessão (2026-12-01), commitados em `dev` (`3d30c886a8` AR-96, `9e20fafd95` AR-62), sem deploy. Detalhes em `docs/architecture-review-2026-11/work_in_progress.md`.

## Observações
- [decisão] AR-62 seguiu a opção (a) escolhida pelo usuário: caminho normal manda os bytes ao core; o com só grava no storage quando o core não recebe (marcador + `replay_pending_ingest` continuam) ou sem URL do core #ingestao
- [feature] Endpoint `POST /api/ocr/events/document-upload` (multipart `event` + `file`): confere tenant/sha256/tamanho, grava `document_original_key`, cria Document + job, apaga o objeto no 409/erro; `document_id` repetido → 200 #backend-core
- [config] URL do upload deriva da `BACKEND_CORE_DOCUMENT_RECEIVED_URL` (ou `BACKEND_CORE_DOCUMENT_UPLOAD_URL`); timeout `DOCUPARSE_CORE_UPLOAD_TIMEOUT_SECONDS` 60 s; `DOCUPARSE_CORE_SYNC_TIMEOUT_SECONDS` removida #backend-com
- [deploy] Core antes ou junto do com: com novo + core antigo cai em 404 → marcador → replay (funciona com atraso). O endpoint JSON `document-received` fica para o com antigo #deploy
- [bug] AR-96: o com só mandava `X-Tenant` no upload manual; e-mail/IMAP/WhatsApp tomavam 400 no core e só entravam pelo replay. Agora `X-Tenant = tenant_slug or tenant_id` #backend-com

## Relações
- relacionado [[AR-95, AR-92 e AR-74b - aviso de OCR incompleto, classificador e NetworkPolicy do core e do com]]
- relacionado [[Revisão de arquitetura 2026-11]]
- estende [[AR-60 e AR-61 - retry do aviso com-core e replay de pendências]]
