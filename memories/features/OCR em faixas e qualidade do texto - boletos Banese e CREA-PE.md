---
title: OCR em faixas e qualidade do texto - boletos Banese e CREA-PE
type: note
permalink: docuparser/features/ocr-em-faixas-e-qualidade-do-texto-boletos-banese-e-crea-pe
tags:
- ocr
- openrouter
- boleto
---

# OCR em faixas e qualidade do texto (2026-12-13, em `dev`, sem commit)

Origem: dois boletos reais voltavam ruins e com `completeness.complete=true`. Banese (boleto pequeno em imagem dentro de página de manual; rota `docling_with_openrouter_fallback`) só com rótulos; CREA-PE escaneado (`openrouter`, qwen2.5-vl-72b, 300 DPI) com dígitos trocados por letras, coluna da esquerda pulada e laço `BSOBBZI…`.

## Observações
- [causa] `frequency_penalty: 0.3` no payload do OCR (`_call_openrouter`). Testado direto no OpenRouter: com 0.3 o Banese volta só rótulos e o CREA troca 0→O, 2→Z, 8→B; sem penalidade, os dois saem certos. Removida. Não recolocar penalidade em OCR. #openrouter
- [fato] O Parasail (provedor do qwen) não reduz a imagem: 2480×3509 px = ~11 mil tokens de prompt. Resolução não era o gargalo do Banese. #openrouter
- [causa] Mesmo sem penalidade, a página inteira do CREA perde a coluna da esquerda (CNPJ 09.795.881/0001-59, Rua da Hora 570, CEP 52020-015). Mudar o prompt não resolveu; ler em faixas resolveu. #ocr
- [design] `infrastructure/page_regions.py`: recorta para o conteúdo, corta páginas altas (≥1000 px, A4 em retrato → 2 faixas) no meio do maior espaço em branco (perfil de tinta suavizado) e amplia região < 1600 px de largura. No CREA o corte cai no pontilhado entre recibo e ficha. Custo em tokens igual; 2 chamadas em série por página.
- [design] `infrastructure/ocr_quality.py`: `labels_only`, `repetition_loop` (≥8 repetições e ≥200 chars, para não pegar tabela de 12 meses de "0,00"), `garbled_numbers`. Página com problema é relida em faixas mais finas se faltar ≥60 s do prazo; o que sobra vai para `pages_low_quality`/`quality_issues` com `complete=false`.
- [design] `process_document._apply_text_quality` confere o texto final de qualquer engine e marca `text_quality_issues` (cria o resumo quando o engine devolve None).
- [testes] `tests/test_ocr_quality.py` (offline). `tests/test_real_pdf_ocr.py` acha os PDFs por `OCR_REAL_PDF_DIR` no container; os do OpenRouter só com `RUN_REAL_OCR=1`. PDFs: `docs_teste/Modelo-de-Boleto-Banese.pdf` e `docs_por_plano_de_contas/Impostos-taxas/img20260526_08221366.pdf` (pasta somente leitura, fora do git).
- [gotcha] 3 testes do backend-ocr falham no container antes desta mudança (`Path(__file__).parents[3]` não existe em `/app`). #testes
- [gotcha] Local: `EXTRACTION_MODEL` default `deepseek/deepseek-chat-v3-0324:free` dá 404; usar p.ex. `deepseek/deepseek-chat-v3-0324` via env do shell no `docker compose up`. #config
- [gotcha] A imagem do frontend no compose quebra (`@tailwindcss/oxide` sem binding linux-musl: lockfile gerado no macOS). Contorno: `npm run dev` no host na 5173. #frontend
- [pendente] `OcrIncompleteAlert` mostra só a linha genérica para página de baixa qualidade; dá para nomear as páginas usando `pages_low_quality`.

## Relações
- complementa [[AR-89 - retry do OpenRouter no OCR e texto incompleto]]
- relacionado [[Pendente - testar modelo de visão alternativo para o OCR]]
