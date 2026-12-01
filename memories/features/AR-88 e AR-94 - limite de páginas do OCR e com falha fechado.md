---
title: AR-88 e AR-94 - limite de páginas do OCR e com falha fechado
type: note
permalink: docuparser/features/ar-88-e-ar-94-limite-de-paginas-do-ocr-e-com-falha-fechado
tags:
- architecture-review
- ocr
- auth
---

# AR-88 e AR-94 (30ª sessão, 2026-11-30, em `dev`, sem deploy)

## AR-88: OCR de escaneado estourava o timeout do core
- [decision] Opção 1, escolhida pelo usuário: o padrão de `OCR_MAX_SCANNED_PAGES` caiu de 30 para 15 (`backend-ocr/infrastructure/pdf_pages.py`). A ~17 s por página no OpenRouter, isso dá ~255 s, abaixo dos 300 s do core #ocr
- [fact] O k8s não define `OCR_MAX_SCANNED_PAGES`, então o padrão novo vale em hml e prod
- [fact] O timeout do core no `/api/v1/process` agora vem de `DOCUPARSE_OCR_TIMEOUT_SECONDS` (padrão 300). Só subir junto com o drain de 330 s do worker, porque o ReadTimeout é permanente #ocr
- [todo] OCR assíncrono fica como solução definitiva futura

## AR-94: com abria sem token em qualquer ambiente
- [decision] `_authenticate_caller` do backend-com usa `internal_endpoints_open_without_token` (`shared/docuparse_auth`): sem token, abre só com `DEPLOYMENT_ENVIRONMENT` dev/local/test; fora disso responde 503 e loga ERROR (por request e no startup) #auth
- [fact] O compose define `development` para o com e o CI define `test`. O `tests/conftest.py` do com fixa `test`
- [gotcha] Rodando com `run_script.sh`, 9 testes do com falham mesmo sem estas mudanças, porque o `.env` local interfere. Com ambiente limpo (`env -i` + PYTHONPATH), passam todos os 65

- relates_to [[Revisão de arquitetura 2026-11]]
