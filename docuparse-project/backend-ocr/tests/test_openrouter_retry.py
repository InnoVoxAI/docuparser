"""AR-89: retry do OpenRouter em erro transitório e aviso de texto incompleto."""

from __future__ import annotations

import time

import fitz
import numpy as np
import pytest
import requests
from application import process_document as process_module
from infrastructure.engines import openrouter_engine
from infrastructure.engines.openrouter_engine import (
    OpenRouterHTTPError,
    OpenRouterOCREngine,
)

OK_BODY = {
    "choices": [
        {
            "message": {
                "content": '{"extracted_text": "texto da pagina", "confidence_0_1": 0.9}'
            }
        }
    ]
}


class FakeResponse:
    def __init__(self, status_code=200, body=None, headers=None, text="") -> None:
        self.status_code = status_code
        self._body = body if body is not None else OK_BODY
        self.headers = headers or {}
        self.text = text or str(self._body)

    def json(self):
        return self._body


@pytest.fixture
def image():
    return np.zeros((10, 10, 3), dtype=np.uint8)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_MODEL", "primary/model")
    monkeypatch.setenv("OPENROUTER_FALLBACK_MODEL", "fallback/model")
    for name in (
        "OPENROUTER_RETRY_MAX_ATTEMPTS",
        "OPENROUTER_RETRY_MAX_WAIT_SECONDS",
        "OCR_DOCUMENT_BUDGET_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    waited: list[float] = []
    monkeypatch.setattr(openrouter_engine, "_sleep", waited.append)
    return waited


def _script_posts(monkeypatch, responses_by_model: dict[str, list]) -> list[str]:
    """Cada chamada consome a próxima resposta da lista do modelo pedido."""
    calls: list[str] = []

    def fake_post(url, headers, json, timeout):
        model = json["model"]
        calls.append(model)
        item = responses_by_model[model].pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(openrouter_engine.requests, "post", fake_post)
    return calls


# ── _post_openrouter ─────────────────────────────────────────────────────────


def test_429_is_retried_honoring_retry_after(monkeypatch, env, sleeps, image):
    calls = _script_posts(
        monkeypatch,
        {
            "primary/model": [
                FakeResponse(429, {"error": "rate"}, headers={"Retry-After": "3"}),
                FakeResponse(),
            ]
        },
    )

    result = openrouter_engine._call_openrouter(image, page_label="page_1")

    assert result["extracted_text"] == "texto da pagina"
    assert calls == ["primary/model", "primary/model"]
    assert sleeps == [3.0]


def test_5xx_uses_exponential_backoff_up_to_max_attempts(
    monkeypatch, env, sleeps, image
):
    _script_posts(
        monkeypatch,
        {"primary/model": [FakeResponse(503), FakeResponse(502), FakeResponse(504)]},
    )

    with pytest.raises(OpenRouterHTTPError) as exc_info:
        openrouter_engine._call_openrouter(image, page_label="page_1")

    assert exc_info.value.status_code == 504
    assert len(sleeps) == 2
    assert 2 <= sleeps[0] <= 3 and 4 <= sleeps[1] <= 5


def test_4xx_is_not_retried(monkeypatch, env, sleeps, image):
    calls = _script_posts(monkeypatch, {"primary/model": [FakeResponse(400)]})

    with pytest.raises(OpenRouterHTTPError):
        openrouter_engine._call_openrouter(image, page_label="page_1")

    assert calls == ["primary/model"]
    assert sleeps == []


def test_read_timeout_is_not_retried(monkeypatch, env, sleeps, image):
    calls = _script_posts(
        monkeypatch, {"primary/model": [requests.ReadTimeout("slow")]}
    )

    with pytest.raises(requests.ReadTimeout):
        openrouter_engine._call_openrouter(image, page_label="page_1")

    assert calls == ["primary/model"]


def test_connection_error_is_retried(monkeypatch, env, sleeps, image):
    calls = _script_posts(
        monkeypatch,
        {"primary/model": [requests.ConnectionError("reset"), FakeResponse()]},
    )

    openrouter_engine._call_openrouter(image, page_label="page_1")

    assert calls == ["primary/model", "primary/model"]


def test_error_body_with_200_is_treated_as_its_code(monkeypatch, env, sleeps, image):
    calls = _script_posts(
        monkeypatch,
        {
            "primary/model": [
                FakeResponse(
                    200,
                    {"error": {"code": 429, "message": "rate-limited upstream"}},
                ),
                FakeResponse(),
            ]
        },
    )

    result = openrouter_engine._call_openrouter(image, page_label="page_1")

    assert result["extracted_text"] == "texto da pagina"
    assert calls == ["primary/model", "primary/model"]


def test_retry_after_longer_than_max_wait_gives_up(monkeypatch, env, sleeps, image):
    monkeypatch.setenv("OPENROUTER_RETRY_MAX_WAIT_SECONDS", "5")
    calls = _script_posts(
        monkeypatch,
        {"primary/model": [FakeResponse(429, headers={"Retry-After": "60"})]},
    )

    with pytest.raises(OpenRouterHTTPError):
        openrouter_engine._call_openrouter(image, page_label="page_1")

    assert calls == ["primary/model"]
    assert sleeps == []


def test_no_retry_past_the_document_deadline(monkeypatch, env, sleeps, image):
    calls = _script_posts(monkeypatch, {"primary/model": [FakeResponse(429)]})
    token = openrouter_engine._document_deadline.set(time.monotonic() + 1)
    try:
        with pytest.raises(OpenRouterHTTPError):
            openrouter_engine._call_openrouter(image, page_label="page_1")
    finally:
        openrouter_engine._document_deadline.reset(token)

    assert calls == ["primary/model"]
    assert sleeps == []


# ── modelo de fallback ───────────────────────────────────────────────────────


def test_exhausted_429_on_primary_falls_back_to_other_model(
    monkeypatch, env, sleeps, image
):
    calls = _script_posts(
        monkeypatch,
        {
            "primary/model": [FakeResponse(429)] * 3,
            "fallback/model": [FakeResponse()],
        },
    )

    result, retried, model_used = (
        openrouter_engine._call_openrouter_with_empty_text_retry(
            image, page_label="page_1", timeout_s=10
        )
    )

    assert calls == ["primary/model"] * 3 + ["fallback/model"]
    assert retried is True
    assert model_used == "fallback/model"
    assert result["_fallback_reason"] == "primary_model_transient_error"


def test_failed_fallback_for_empty_page_marks_the_page(monkeypatch, env, image):
    empty = {"choices": [{"message": {"content": '{"extracted_text": ""}'}}]}
    monkeypatch.setenv("OPENROUTER_RETRY_MAX_ATTEMPTS", "1")
    _script_posts(
        monkeypatch,
        {
            "primary/model": [FakeResponse(200, empty)],
            "fallback/model": [FakeResponse(429)],
        },
    )

    result, retried, model_used = (
        openrouter_engine._call_openrouter_with_empty_text_retry(
            image, page_label="page_1", timeout_s=10
        )
    )

    assert retried is True
    assert model_used == "primary/model"
    assert "429" in result["_empty_text_retry"]["fallback_error"]


# ── completude ───────────────────────────────────────────────────────────────


def _pdf(pages: int) -> bytes:
    document = fitz.open()
    for _ in range(pages):
        document.new_page(width=100, height=100)
    content = document.tobytes()
    document.close()
    return content


def test_image_pdf_reports_failed_and_truncated_pages(monkeypatch):
    def fake_call(img, page_label, timeout_s):
        if page_label == "page_2":
            raise OpenRouterHTTPError(429, "rate-limited upstream")
        if page_label == "page_3":
            return {"extracted_text": "parcial", "_truncated": True}, False, "m"
        if page_label == "page_4":
            empty = {
                "extracted_text": "",
                "_empty_text_retry": {"fallback_error": "OpenRouter HTTP 429: x"},
            }
            return empty, True, "m"
        return {"extracted_text": "ok"}, False, "m"

    monkeypatch.setattr(
        openrouter_engine, "_call_openrouter_with_empty_text_retry", fake_call
    )
    engine = OpenRouterOCREngine.__new__(OpenRouterOCREngine)

    result = engine._process_image_pdf(_pdf(4), {"mode": "image"})

    assert result["raw_text"] == "ok\n\nparcial"
    assert result["_meta"]["completeness"] == {
        "complete": False,
        "pages_total": 4,
        "pages_failed": ["page_2", "page_4"],
        "pages_truncated": ["page_3"],
        "pages_low_quality": [],
    }


def test_image_pdf_complete_when_every_page_reads(monkeypatch):
    monkeypatch.setattr(
        openrouter_engine,
        "_call_openrouter_with_empty_text_retry",
        lambda img, page_label, timeout_s: ({"extracted_text": "ok"}, False, "m"),
    )
    engine = OpenRouterOCREngine.__new__(OpenRouterOCREngine)

    result = engine._process_image_pdf(_pdf(2), {"mode": "image"})

    assert result["_meta"]["completeness"]["complete"] is True


def test_process_sets_and_clears_the_document_deadline(monkeypatch, env):
    seen: list[float | None] = []

    def fake_process(self, content, meta):
        seen.append(openrouter_engine._document_deadline.get())
        return {}

    monkeypatch.setattr(OpenRouterOCREngine, "_process", fake_process)

    OpenRouterOCREngine().process(b"x", {"deadline_monotonic": 123.0})

    assert seen == [123.0]
    assert openrouter_engine._document_deadline.get() is None


# ── process_document ─────────────────────────────────────────────────────────


class FakeEngine:
    def __init__(self, result) -> None:
        self.result = result
        self.metadata = None

    def process(self, file_bytes, metadata):
        self.metadata = metadata
        return self.result


def test_process_document_exposes_completeness_and_deadline(monkeypatch):
    completeness = {
        "complete": False,
        "pages_total": 2,
        "pages_failed": ["page_2"],
        "pages_truncated": [],
        "pages_low_quality": [],
    }
    engine = FakeEngine({"raw_text": "texto", "_meta": {"completeness": completeness}})
    monkeypatch.setattr(process_module, "classify_document", lambda *_: "scanned_image")
    monkeypatch.setattr(
        process_module.engine_resolver, "get_engine", lambda *_: "openrouter"
    )
    monkeypatch.setattr(process_module, "ENGINE_REGISTRY", {"openrouter": engine})

    response = process_module.process_document(b"%PDF", "a.pdf")

    assert response["ocr_completeness"] == completeness
    assert engine.metadata["deadline_monotonic"] > time.monotonic()


def test_process_document_drops_completeness_of_discarded_fallback_text(
    monkeypatch,
):
    docling = FakeEngine(
        {
            "raw_text": "x" * 100,
            "document_info": {"page_count": 1},
            "_meta": {"fallback_recommended": True},
        }
    )
    openrouter = FakeEngine(
        {"raw_text": "y", "_meta": {"completeness": {"complete": False}}}
    )
    monkeypatch.setattr(process_module, "classify_document", lambda *_: "digital_pdf")
    monkeypatch.setattr(
        process_module.engine_resolver, "get_engine", lambda *_: "docling"
    )
    monkeypatch.setattr(
        process_module,
        "ENGINE_REGISTRY",
        {"docling": docling, "openrouter": openrouter},
    )

    response = process_module.process_document(b"%PDF", "a.pdf")

    # O texto do OpenRouter (1 char) não substituiu o do Docling.
    assert response["raw_text"] == "x" * 100
    assert response["ocr_completeness"] is None
