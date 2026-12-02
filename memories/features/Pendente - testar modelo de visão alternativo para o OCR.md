---
title: Pendente - testar modelo de visão alternativo para o OCR
type: note
permalink: docuparser/features/pendente-testar-modelo-de-visao-alternativo-para-o-ocr
tags:
- ocr
- openrouter
- pendente
---

# Pendente: testar modelo de visão alternativo para o OCR (registrado em 2026-12-01, 31ª sessão)

Status: **a fazer**. O usuário pediu para deixar registrado e fazer o teste depois.

## Por quê
- [achado] Em hml e prod, `OPENROUTER_MODEL` e `OPENROUTER_FALLBACK_MODEL` são o mesmo `qwen/qwen2.5-vl-72b-instruct` (`innovox-kubernetes-deployments/apps/docuparser/{hml,prod}/config-map.yaml`). Por isso o fallback de modelo do AR-89 (depois dos retries de 429/5xx), o de página vazia e o de modelo sem suporte a imagem nunca acontecem.
- [achado] Em 2026-12-01, o endpoint público `GET https://openrouter.ai/api/v1/models/<id>/endpoints` mostrou um único provedor (Parasail) para o qwen2.5-vl-72b. Isso explica o "rate-limited upstream" do smoke da 0.0.17: o OpenRouter não tem para onde desviar.
- [ideia] Se o teste for bom, considerar trocar também o primário, que tem o mesmo ponto único de falha. É uma decisão maior, porque muda o texto de todos os documentos.

## Candidatos sugeridos (preços do OpenRouter em 2026-12-01, entrada/saída por 1M tokens)
- `google/gemini-2.5-flash`: 3 endpoints Google, $0,30/$2,50. Primeiro a testar. Medir se o "thinking" gasta tempo e `max_tokens`.
- `anthropic/claude-haiku-5.5`: 5 provedores, $0,10/$0,50. A sugestão veio de um modelo Claude (conflito de interesse); o teste decide.
- `qwen/qwen3-vl-235b-a22b-instruct`: 3 provedores, mas um é o Parasail. $0,21/$1,90.
- Referência: o qwen2.5-vl-72b atual custa $0,80/$1,00.

## Como testar
- Script: `docuparse-project/backend-ocr/scripts/compare_ocr_models.py`. Usa o prompt de produção (`_call_openrouter` com `model_override`), PDF a 300 DPI, 1 tentativa por padrão (`--with-retry` liga o retry do AR-89) e `--dry-run` para contar as chamadas.
- Rodar de `backend-ocr`: `/docuparser/run_script.sh .venv/bin/python scripts/compare_ocr_models.py --max-pages 3 <escaneado.pdf> <manuscrito.jpg> <recibo.jpg>`. Sem `--models`, usa o qwen atual mais os 3 candidatos.
- Gasta créditos do OpenRouter (chave do `.env`). A pasta `docs_teste/` não existe no dev container, então é preciso trazer os documentos de teste.
- Avaliar em `summary.md` e nos `page_N.txt`: fidelidade de acentos, números, valores e datas; `parse_error`; truncamento; tempo por página (o prazo é de 270 s para até 15 páginas).

## Depois do teste
- Trocar `OPENROUTER_FALLBACK_MODEL` no `config-map.yaml` de hml e prod: branch no repo k8s, o usuário faz o merge e reinicia o ocr.
- Validar no smoke: `openrouter_retry` seguido de `_fallback_reason=primary_model_transient_error` no log.

## Relações
- relates_to [[AR-89 - retry do OpenRouter no OCR e texto incompleto]]
