"""AR-37: OCR por imagem renderiza uma página por vez e recusa PDF escaneado grande."""

from __future__ import annotations

import fitz
import numpy as np
import pytest
from api.app import app
from api.routes import document as document_route
from application import process_document as process_module
from fastapi.testclient import TestClient
from infrastructure import pdf_pages
from infrastructure.engines import openrouter_engine
from infrastructure.engines.openrouter_engine import OpenRouterOCREngine
from infrastructure.engines.tesseract_engine import TesseractEngine
from infrastructure.pdf_pages import (
    DEFAULT_MAX_SCANNED_PAGES,
    MAX_SCANNED_PAGES_ENV,
    ScannedPdfTooLargeError,
    iter_pdf_page_images,
    max_scanned_pages,
)


def _pdf(pages: int) -> bytes:
    document = fitz.open()
    for _ in range(pages):
        document.new_page(width=200, height=200)
    content = document.tobytes()
    document.close()
    return content


@pytest.fixture
def rendered(monkeypatch) -> list[int]:
    """Conta as páginas renderizadas (chamadas a get_pixmap)."""
    calls: list[int] = []
    original = fitz.Page.get_pixmap

    def counting(self, *args, **kwargs):
        calls.append(self.number)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(fitz.Page, "get_pixmap", counting)
    return calls


class FakeEngine:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result = result or {"raw_text": "texto", "_meta": {}}
        self.error = error
        self.calls = 0

    def process(self, file_bytes, metadata):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


# ── max_scanned_pages ────────────────────────────────────────────────────────


def test_limit_defaults_to_15(monkeypatch) -> None:
    # AR-88: 15 páginas a ~17 s cabem nos 300 s do core; 30 não cabiam.
    monkeypatch.delenv(MAX_SCANNED_PAGES_ENV, raising=False)
    assert max_scanned_pages() == DEFAULT_MAX_SCANNED_PAGES == 15


@pytest.mark.parametrize("raw", ["abc", "0", "-5"])
def test_invalid_limit_falls_back_to_default(monkeypatch, raw) -> None:
    monkeypatch.setenv(MAX_SCANNED_PAGES_ENV, raw)
    assert max_scanned_pages() == DEFAULT_MAX_SCANNED_PAGES


def test_limit_comes_from_env(monkeypatch) -> None:
    monkeypatch.setenv(MAX_SCANNED_PAGES_ENV, "120")
    assert max_scanned_pages() == 120


# ── iter_pdf_page_images ─────────────────────────────────────────────────────


def test_pages_are_rendered_lazily_one_at_a_time(rendered) -> None:
    pages = iter_pdf_page_images(_pdf(3), dpi=72)
    assert rendered == []

    first = next(pages)
    assert rendered == [0]
    assert isinstance(first, np.ndarray)
    assert first.shape == (200, 200, 3)

    assert len(list(pages)) == 2
    assert rendered == [0, 1, 2]


def test_over_the_limit_raises_before_rendering(monkeypatch, rendered) -> None:
    monkeypatch.setenv(MAX_SCANNED_PAGES_ENV, "2")

    with pytest.raises(ScannedPdfTooLargeError) as excinfo:
        iter_pdf_page_images(_pdf(3), dpi=72)

    assert excinfo.value.page_count == 3
    assert excinfo.value.max_pages == 2
    assert "3 páginas excede o limite de 2" in str(excinfo.value)
    assert rendered == []


def test_at_the_limit_is_accepted(monkeypatch) -> None:
    monkeypatch.setenv(MAX_SCANNED_PAGES_ENV, "3")
    assert len(list(iter_pdf_page_images(_pdf(3), dpi=72))) == 3


# ── engines ──────────────────────────────────────────────────────────────────


def test_openrouter_sends_each_page_as_soon_as_it_is_rendered(
    monkeypatch, rendered
) -> None:
    rendered_at_call: list[int] = []

    def fake_call(img, page_label, timeout_s):
        rendered_at_call.append(len(rendered))
        return {"text": page_label}, False, "model"

    monkeypatch.setattr(
        openrouter_engine, "_call_openrouter_with_empty_text_retry", fake_call
    )
    monkeypatch.setattr(openrouter_engine, "_extract_ocr_text", lambda r: r["text"])

    engine = OpenRouterOCREngine.__new__(OpenRouterOCREngine)
    result = engine._process_image_pdf(_pdf(3), {"class": "scanned"})

    # Na chamada da página k só k páginas foram renderizadas: nada é acumulado.
    assert rendered_at_call == [1, 2, 3]
    assert result["raw_text"] == "page_1\n\npage_2\n\npage_3"


def test_openrouter_refuses_a_big_scanned_pdf_without_calling_the_api(
    monkeypatch,
) -> None:
    monkeypatch.setenv(MAX_SCANNED_PAGES_ENV, "2")

    def must_not_call(*args, **kwargs):
        raise AssertionError("OpenRouter não deveria ser chamado")

    monkeypatch.setattr(
        openrouter_engine, "_call_openrouter_with_empty_text_retry", must_not_call
    )
    engine = OpenRouterOCREngine.__new__(OpenRouterOCREngine)

    with pytest.raises(ScannedPdfTooLargeError):
        engine._process_image_pdf(_pdf(3), {"class": "scanned"})


def test_tesseract_refuses_a_big_pdf(monkeypatch, rendered) -> None:
    monkeypatch.setenv(MAX_SCANNED_PAGES_ENV, "2")
    engine = TesseractEngine.__new__(TesseractEngine)

    with pytest.raises(ScannedPdfTooLargeError):
        engine.process(_pdf(3))

    assert rendered == []


def test_tesseract_processes_pdf_page_by_page(monkeypatch, rendered) -> None:
    rendered_at_call: list[int] = []
    engine = TesseractEngine.__new__(TesseractEngine)

    def fake_page(page_image):
        rendered_at_call.append(len(rendered))
        return {"raw_text": f"p{len(rendered)}", "_meta": {"avg_confidence": 90.0}}

    monkeypatch.setattr(engine, "_process_pdf_page", fake_page)

    result = engine.process(_pdf(2))

    assert rendered_at_call == [1, 2]
    assert result["raw_text"] == "p1\n\np2"


# ── process_document e rota ──────────────────────────────────────────────────


def test_process_document_does_not_fall_back_when_the_pdf_is_too_big(
    monkeypatch,
) -> None:
    fallback = FakeEngine()
    monkeypatch.setattr(
        process_module, "classify_document", lambda filename, content: "scanned_image"
    )
    monkeypatch.setattr(
        process_module,
        "ENGINE_REGISTRY",
        {
            "openrouter": FakeEngine(error=ScannedPdfTooLargeError(170, 30)),
            "tesseract": fallback,
        },
    )

    with pytest.raises(ScannedPdfTooLargeError):
        process_module.process_document(b"%PDF", "scan.pdf")

    assert fallback.calls == 0


def test_process_document_fails_when_sparse_docling_text_needs_a_too_big_ocr(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        process_module, "classify_document", lambda filename, content: "digital_pdf"
    )
    monkeypatch.setattr(
        process_module,
        "ENGINE_REGISTRY",
        {
            "docling": FakeEngine(
                {
                    "raw_text": "rodapé",
                    "document_info": {"page_count": 170},
                    "_meta": {"engine": "docling", "fallback_recommended": True},
                }
            ),
            "openrouter": FakeEngine(error=ScannedPdfTooLargeError(170, 30)),
        },
    )

    with pytest.raises(ScannedPdfTooLargeError):
        process_module.process_document(b"%PDF", "scan.pdf")


def test_process_endpoint_returns_422_for_a_too_big_scanned_pdf(monkeypatch) -> None:
    def too_big(**kwargs):
        raise ScannedPdfTooLargeError(170, 30)

    monkeypatch.setattr(document_route, "process_document", too_big)
    client = TestClient(app)

    response = client.post(
        "/api/v1/process",
        files={"file": ("scan.pdf", b"%PDF-1.7", "application/pdf")},
    )

    assert response.status_code == 422
    assert "170 páginas excede o limite de 30" in response.json()["detail"]
    assert pdf_pages.MAX_SCANNED_PAGES_ENV in response.json()["detail"]
