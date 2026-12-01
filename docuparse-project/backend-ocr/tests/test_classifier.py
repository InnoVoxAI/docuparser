from __future__ import annotations

from pathlib import Path

import pytest
from domain.classifier import CLASS_DIGITAL_PDF, classify_document


def test_text_pdf_with_more_text_blocks_than_image_blocks_is_digital_pdf() -> None:
    fixture = (
        Path(__file__).resolve().parents[3]
        / "docs_teste"
        / "26116062208629869000101000000000000625120022507574 - Condominio do Edificio Recife Colonial.pdf"
    )
    if not fixture.exists():
        pytest.skip(
            f"fixture local ausente: {fixture.name} (docs_teste/ não é versionado)"
        )

    assert classify_document(fixture.name, fixture.read_bytes()) == CLASS_DIGITAL_PDF


# ── AR-92: escaneado sem camada de texto não pode cair no digital_pdf padrão ──


def _scanned_like_pdf() -> bytes:
    """PDF de uma página só com imagem, sem texto, e de baixa densidade de arestas.

    Reproduz o smoke de hml da 0.0.17: txtblocks=0 e image_like_pages=0. Antes,
    nenhuma regra de texto ou de imagem disparava e o classificador caía no
    `return CLASS_DIGITAL_PDF` final ("Linha 4").
    """
    import cv2
    import fitz
    import numpy as np

    image = np.full((1100, 850, 3), 245, dtype=np.uint8)
    for row in range(6):
        y = 150 + row * 60
        cv2.rectangle(image, (100, y), (650, y + 6), (215, 215, 215), -1)
    ok, png = cv2.imencode(".png", image)
    assert ok

    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=png.tobytes())
    content = doc.tobytes()
    doc.close()
    return content


def _text_pdf() -> bytes:
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    for line in range(30):
        page.insert_text(
            (50, 60 + line * 24),
            f"Linha {line:02d} da nota fiscal de servico valor total R$ 1.234,56",
            fontsize=11,
        )
    content = doc.tobytes()
    doc.close()
    return content


def test_pdf_without_text_layer_is_scanned_image() -> None:
    from domain.classifier import CLASS_SCANNED_IMAGE

    assert classify_document("boleto.pdf", _scanned_like_pdf()) == CLASS_SCANNED_IMAGE


def test_pdf_with_text_layer_stays_digital_pdf() -> None:
    assert classify_document("nota.pdf", _text_pdf()) == CLASS_DIGITAL_PDF
