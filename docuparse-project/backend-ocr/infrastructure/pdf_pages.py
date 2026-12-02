"""Renderização de páginas de PDF para OCR por imagem (AR-37).

Os engines que fazem OCR por imagem (openrouter e tesseract) transformavam todas as
páginas em imagem de uma vez, numa lista. A 300 DPI uma página A4 ocupa uns 26 MB, e um
PDF escaneado de 170 páginas estourava o limit de memória do pod (OOMKilled). Como a queda
chega ao core como erro de conexão (transitório), o job era repetido até esgotar as
tentativas, derrubando o OCR de todo mundo a cada vez.

Aqui as páginas saem uma por vez (gerador), e um PDF acima de `OCR_MAX_SCANNED_PAGES`
páginas é recusado antes de qualquer renderização com `ScannedPdfTooLargeError`. A rota
devolve 422, que o core trata como falha permanente (o documento vai para OCR_FAILED na
primeira tentativa).

O padrão caiu de 30 para 15 páginas no AR-88: a ~17 s por página no OpenRouter, um PDF de
23 páginas levou 383 s, e o core desiste em 300 s (`DOCUPARSE_OCR_TIMEOUT_SECONDS`, que fica
abaixo do drain de 330 s do worker). O OCR terminava e devolvia 200 a um pedido abandonado,
com a chamada paga perdida. Com 15 páginas são ~255 s, dentro do prazo.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator

import cv2
import fitz
import numpy as np

logger = logging.getLogger(__name__)

MAX_SCANNED_PAGES_ENV = "OCR_MAX_SCANNED_PAGES"
DEFAULT_MAX_SCANNED_PAGES = 15


class ScannedPdfTooLargeError(Exception):
    """PDF com mais páginas do que o OCR por imagem aceita."""

    def __init__(self, page_count: int, max_pages: int) -> None:
        self.page_count = page_count
        self.max_pages = max_pages
        super().__init__(
            f"PDF escaneado com {page_count} páginas excede o limite de {max_pages} "
            f"páginas do OCR por imagem ({MAX_SCANNED_PAGES_ENV})."
        )


def max_scanned_pages() -> int:
    """Limite de páginas do OCR por imagem, lido a cada chamada (env)."""
    raw = os.getenv(MAX_SCANNED_PAGES_ENV, "").strip()
    if not raw:
        return DEFAULT_MAX_SCANNED_PAGES
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value <= 0:
        logger.warning(
            "%s inválido (%r); usando o padrão %s",
            MAX_SCANNED_PAGES_ENV,
            raw,
            DEFAULT_MAX_SCANNED_PAGES,
        )
        return DEFAULT_MAX_SCANNED_PAGES
    return value


def iter_pdf_page_images(content: bytes, dpi: int) -> Iterator[np.ndarray]:
    """Confere o limite de páginas e devolve um gerador de páginas em BGR.

    A checagem roda já na chamada (não no primeiro `next`), antes de renderizar
    qualquer página. Só uma página fica em memória por vez: quem consome não deve
    guardar as imagens.
    """
    document = fitz.open(stream=content, filetype="pdf")
    try:
        page_count = document.page_count
        limit = max_scanned_pages()
        if page_count > limit:
            raise ScannedPdfTooLargeError(page_count, limit)
    except BaseException:
        document.close()
        raise
    return _render_pages(document, dpi)


def _render_pages(document: fitz.Document, dpi: int) -> Iterator[np.ndarray]:
    zoom = dpi / 72.0
    matrix = fitz.Matrix(zoom, zoom)
    try:
        for page in document:
            pixmap = page.get_pixmap(matrix=matrix, alpha=False)
            rgb = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(
                pixmap.height, pixmap.width, pixmap.n
            )
            # cvtColor copia; depois disso o pixmap pode ser liberado.
            bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
            del rgb, pixmap
            yield bgr
    finally:
        document.close()
