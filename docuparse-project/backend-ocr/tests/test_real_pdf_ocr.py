"""OCR em PDFs reais, que não são versionados (dados de clientes e de bancos).

Os arquivos ficam na raiz do repositório (`docs_teste/`, `docs_por_plano_de_contas/`,
ambos fora do git) ou, no container, numa pasta montada indicada por `OCR_REAL_PDF_DIR`
(procurada pelo caminho e pelo nome do arquivo). Sem o arquivo, o teste é pulado.

Os testes que chamam o OpenRouter (pagos, ~1–3 min, sujeitos a 429) só rodam com
`RUN_REAL_OCR=1` e `OPENROUTER_API_KEY` definidos:

    docker compose run --rm \\
      -v "$PWD/../docs_por_plano_de_contas:/fixtures/docs_por_plano_de_contas:ro" \\
      -v "$PWD/../docs_teste:/fixtures/docs_teste:ro" \\
      -e OCR_REAL_PDF_DIR=/fixtures -e RUN_REAL_OCR=1 \\
      backend-ocr uv run pytest tests/test_real_pdf_ocr.py -v
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from application.process_document import process_document
from infrastructure.engines.docling_engine import DoclingEngine
from infrastructure.ocr_quality import assess_ocr_text
from infrastructure.page_regions import split_into_regions
from infrastructure.pdf_pages import iter_pdf_page_images

_PARENTS = Path(__file__).resolve().parents
REPO_ROOT = _PARENTS[3] if len(_PARENTS) > 3 else None

ANYSCANNER = "docs_teste/AnyScanner_12_09_2025.pdf"
# Página 6 do manual de boleto do Banese: boleto pequeno em imagem, no meio de
# uma página com camada de texto só no cabeçalho e no rodapé.
BANESE = "docs_teste/Modelo-de-Boleto-Banese.pdf"
# Boleto de A.R.T. do CREA-PE escaneado (uma página, só imagem).
CREA_PE = "docs_por_plano_de_contas/Impostos-taxas/img20260526_08221366.pdf"


def _fixture(relative: str) -> Path:
    candidates = []
    override = os.getenv("OCR_REAL_PDF_DIR", "").strip()
    if override:
        candidates += [Path(override) / relative, Path(override) / Path(relative).name]
    if REPO_ROOT is not None:
        candidates.append(REPO_ROOT / relative)
    for path in candidates:
        if path.exists():
            return path
    pytest.skip(f"fixture local ausente: {relative} (não é versionado)")


real_ocr = pytest.mark.skipif(
    os.getenv("RUN_REAL_OCR") != "1" or not os.getenv("OPENROUTER_API_KEY"),
    reason="OCR real no OpenRouter: defina RUN_REAL_OCR=1 e OPENROUTER_API_KEY",
)


def test_anyscanner_pdf_runs_with_local_tesseract() -> None:
    pdf = _fixture(ANYSCANNER)
    result = process_document(
        pdf.read_bytes(),
        pdf.name,
        selected_engine="tesseract",
        legacy_extraction=False,
    )

    assert result["engine_used"] == "tesseract"
    assert result["document_info"]["page_count"] == 1
    assert len(result["raw_text"].strip()) > 20
    assert result["fields"] == {}
    assert result["semantic_extraction_enabled"] is False


# ── Sem rede ────────────────────────────────────────────────────────────────


def test_banese_text_layer_is_too_scarce_so_image_ocr_is_needed() -> None:
    result = DoclingEngine().process(_fixture(BANESE).read_bytes())

    assert result["_meta"]["fallback_recommended"] is True
    assert "27/06/2020" not in result["raw_text"]


def test_crea_page_is_cut_between_receipt_and_bank_slip() -> None:
    (page,) = list(iter_pdf_page_images(_fixture(CREA_PE).read_bytes(), dpi=300))

    regions = split_into_regions(page)

    assert len(regions) == 2
    # O corte cai no pontilhado entre o recibo e a ficha de compensação
    # (~54 % da página), não no meio de um bloco de texto.
    assert 0.45 < regions[0].shape[0] / page.shape[0] < 0.62


# ── OpenRouter de verdade ───────────────────────────────────────────────────


def _assert_complete(result: dict) -> str:
    text = result["raw_text"]
    assert assess_ocr_text(text) == [], text
    assert result["ocr_completeness"]["complete"] is True, result["ocr_completeness"]
    return text


@real_ocr
def test_banese_embedded_boleto_values_are_read() -> None:
    pdf = _fixture(BANESE)
    result = process_document(pdf.read_bytes(), pdf.name)

    assert result["engine_used"] == "docling_with_openrouter_fallback"
    text = _assert_complete(result)
    for value in ("27/06/2020", "20.000,00", "04/02/2020", "015/01055785-5", "000004683"):
        assert value in text, value
    assert re.search(r"Carteira[\s\S]{0,120}?(?<![\d.,/])8(?![\d.,/])", text), text


@real_ocr
def test_crea_scan_reads_left_column_and_digits() -> None:
    pdf = _fixture(CREA_PE)
    result = process_document(pdf.read_bytes(), pdf.name)

    assert result["engine_used"] == "openrouter"
    text = _assert_complete(result)
    for value in (
        "09.795.881/0001-59",  # CNPJ do beneficiário (coluna da esquerda e ficha)
        "Rua da Hora, 570",
        "52020-015",  # CEP: só existe na coluna da esquerda
        "02.819.556/0001-30",  # CNPJ do pagador
        "30/05/2026",
        "108,39",
    ):
        assert value in text, value
    assert "BSOBBZ" not in text
