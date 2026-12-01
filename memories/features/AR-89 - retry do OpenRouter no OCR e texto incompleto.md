---
title: AR-89 - retry do OpenRouter no OCR e texto incompleto
type: note
permalink: docuparser/features/ar-89-retry-do-open-router-no-ocr-e-texto-incompleto
tags:
- architecture-review
- ocr
- openrouter
---

# AR-89 (31ª sessão, 2026-12-01, em `dev`, sem deploy)

Origem: no smoke de hml da 0.0.17, um escaneado de 23 páginas teve 6 páginas com 429 ("qwen2.5-vl-72b-instruct is temporarily rate-limited upstream") e 3 truncadas. O texto saiu incompleto sem nenhum aviso.

## Observações
- [ocr] `_post_openrouter` em `backend-ocr/infrastructure/engines/openrouter_engine.py` repete 429, 500/502/503/504, corpo 200 com `{"error": {"code": ...}}` e erro de conexão. Timeout de leitura e os outros 4xx não repetem. #retry
- [config] `OPENROUTER_RETRY_MAX_ATTEMPTS`=3 por modelo; `OPENROUTER_RETRY_MAX_WAIT_SECONDS`=20 (um `Retry-After` maior que isso desiste sem esperar); `OCR_DOCUMENT_BUDGET_SECONDS`=270, contado desde a chegada do pedido e abaixo dos 300 s do core. Subir junto com `DOCUPARSE_OCR_TIMEOUT_SECONDS`.
- [design] O prazo vai do `process_document` ao engine como `metadata.deadline_monotonic` e fica guardado num ContextVar (`_document_deadline`). Assim a assinatura de `_call_openrouter`, que os testes substituem, não muda.
- [design] Esgotados os retries do primário com erro transitório, a página vai para `OPENROUTER_FALLBACK_MODEL` (`_fallback_reason=primary_model_transient_error`).
- [gotcha] Em hml e prod, `OPENROUTER_MODEL` e `OPENROUTER_FALLBACK_MODEL` são o mesmo qwen, então a troca de modelo não acontece; só o retry atua. Escolher outro fallback é decisão do usuário. #config
- [design] `_meta.completeness` = `{complete, pages_total, pages_failed, pages_truncated}`. A resposta do `/api/v1/process` traz `ocr_completeness` (None nos outros engines e quando o fallback não substituiu o texto do Docling). Página vazia no primário com falha no fallback conta como falha (`fallback_error`).
- [core] O resumo fica em `ocr.completeness` no JSON do texto bruto, e portanto no `ocr_metadata` da API, mais o WARNING `ocr_text_incomplete`. O status do documento não muda.
- [pendente] O front ainda não mostra o aviso de texto incompleto.
- [pendente] Semáforo de concorrência, circuit breaker e retry na extração continuam no AR-54.

## Relações
- relates_to [[AR-88 e AR-94 - limite de páginas do OCR e com falha fechado]]
- relates_to [[Smoke da 0.0.17 em hml e AR-68 - logging do com e do langextract]]
