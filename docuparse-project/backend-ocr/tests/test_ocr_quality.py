"""OCR que volta incompleto mas marcado como completo (boletos Banese e CREA-PE).

Os textos abaixo são saídas reais do qwen2.5-vl-72b para os dois boletos: com
frequency_penalty=0.3 (só rótulos; dígitos trocados por letras) e sem ele (bom).
"""

from __future__ import annotations

import time

import cv2
import numpy as np
import pytest
from application import process_document as process_module
from infrastructure.engines import openrouter_engine
from infrastructure.ocr_quality import (
    GARBLED_NUMBERS,
    LABELS_ONLY,
    REPETITION_LOOP,
    assess_ocr_text,
    cap_repetition_loops,
)
from infrastructure.page_regions import split_into_regions

BANESE_LABELS_ONLY = (
    "Pode\nContar Banese\nVersão 1.6\n3.3. Modelo do boleto\nBanese |047-7|\n"
    "Local de pagamento\nPagável preferencialmente na rede Banese\nBeneficiário\n"
    "Teste Daniela de Oliveira Nome - CPF/CNPJ: 007.995.835-45\n"
    "RUA B 872, LOTEAMENTO RIO MAR - Centro - Barra Dos Coqueiros - SE - 49140-000\n"
    "Data do documento N.do documento Espécie doc Aceite Data processamento "
    "Vencimento Agência/Código beneficiário Nosso número (-) Valor documento "
    "(+) Descontos/Abatimentos (-) Valor cobrado Pagador Janis Joplin"
)

BANESE_GOOD = (
    "Banese |047-7|\n04791.50104 55785.500004 04683.047387 5 82990002000000\n"
    "Local de pagamento\nPagável preferencialmente na rede Banese\nBeneficiário\n"
    "Teste Daniela de Oliveira Nome - CPF/CNPJ: 007.995.835-45\n"
    "Data do documento\nN. do documento\nEspécie doc\nAceite\nData processamento\n"
    "Vencimento\n04/02/2020\n20\nA\n04/02/2020\n27/06/2020\n"
    "Agência/Código beneficiário\n015/01055785-5\nNosso número\n000004683\n"
    "Uso do banco\nCarteira\nEspécie\n(=) Valor documento\n8\nR$\n20.000,00\n"
)

CREA_GARBLED = (
    "Local de Pagamento Vencimento:\n"
    "Pagável em qualquer Banco até o vencimento 3O/O5/2OZG\n"
    "Beneficiário Agência / Código Beneficiário:\n"
    "data Documento N°do Documento Espécie Doc. Aceite Data Processamento\n"
    "ZO/O5/ZOGG BSOBBZIAOOI DM N ZO/O5/ZOGG ZZIOIZSGSZOSBSSIAZOI-O\n"
    "IZ R$ X IOB,Zg\nPagador ED.AVIS LIBERTA OZ.SIZ.SSS/SOOI-ZO\n"
)

CREA_GOOD = (
    "CREA-PE\nConselho Regional de Engenharia e\nAgronomia de Pernambuco\n"
    "CNPJ: 09.795.881/0001-59\nRua da Hora, 570, Espinheiro - Recife -\nPE\n"
    "CEP: 52020-015\nVencimento\n30/05/2026\nBeneficiário\n"
    "CREA-PE - Conselho Regional de Engenharia e Agronomia de Pernambuco\n"
    "Agência / Código Beneficiário\n3234-4 / 90506-2\n"
    "20/05/2026 8308831401 DM N 20/05/2026 28101598308831401-0\n"
    "17 R$ X 108,39\nPagador\nED. AVIS LIBERTA\n02.819.556/0001-30\n"
)

LOOP = "Nosso Número ZZIOIZ" + "BSOBBZI" * 400


# ── ocr_quality ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("text", [BANESE_GOOD, CREA_GOOD, BANESE_GOOD * 2, ""])
def test_good_text_has_no_issues(text):
    assert assess_ocr_text(text) == []


def test_labels_without_values_are_flagged():
    assert assess_ocr_text(BANESE_LABELS_ONLY) == [LABELS_ONLY]


def test_digits_read_as_letters_are_flagged():
    assert GARBLED_NUMBERS in assess_ocr_text(CREA_GARBLED)


def test_repetition_loop_is_flagged_and_capped():
    assert REPETITION_LOOP in assess_ocr_text(LOOP)

    capped, loops = cap_repetition_loops(LOOP + "\nAutenticação Mecânica")

    assert loops == 1
    assert len(capped) < 60
    assert capped.endswith("\nAutenticação Mecânica")
    assert REPETITION_LOOP not in assess_ocr_text(capped)


@pytest.mark.parametrize(
    "text",
    [
        "Jan Fev Mar Abr Mai Jun Jul Ago Set Out Nov Dez\n" + "R$ 0,00 | " * 12,
        "." * 400,
        "| --- " * 60,
        "Nosso número 0000000000000000000004683",
    ],
)
def test_legit_repetitions_are_not_loops(text):
    assert REPETITION_LOOP not in assess_ocr_text(text)
    assert cap_repetition_loops(text) == (text, 0)


# ── page_regions ─────────────────────────────────────────────────────────────


def _page_with_blocks(height=3508, width=2480, blocks=((300, 1500), (1900, 3200))):
    page = np.full((height, width, 3), 255, dtype=np.uint8)
    for top, bottom in blocks:
        for y in range(top, bottom, 60):  # linhas de "texto"
            cv2.rectangle(page, (200, y), (2200, y + 30), (0, 0, 0), -1)
    return page


def test_tall_page_is_cropped_and_cut_in_the_blank_gap():
    page = _page_with_blocks()

    regions = split_into_regions(page)

    assert len(regions) == 2
    # Cortou no vão em branco (1500–1900): nenhuma faixa parte uma linha.
    heights = [r.shape[0] for r in regions]
    assert sum(heights) < page.shape[0]  # margens em branco recortadas
    top_band_rows = (regions[0] < 128).any(axis=(1, 2))
    assert not top_band_rows[-5:].any()


def test_small_embedded_region_is_upscaled():
    page = np.full((1200, 2480, 3), 255, dtype=np.uint8)
    cv2.rectangle(page, (900, 400), (1600, 800), (0, 0, 0), 2)
    cv2.putText(page, "27/06/2020", (950, 600), cv2.FONT_HERSHEY_SIMPLEX, 1, 0, 2)

    (region,) = split_into_regions(page, bands=1)

    assert region.shape[1] >= 1600
    assert region.shape[1] <= int((700 + 2 * 25) * 2.5) + 1


def test_tiny_image_is_left_alone():
    tiny = np.zeros((10, 10, 3), dtype=np.uint8)
    regions = split_into_regions(tiny)
    assert len(regions) == 1 and regions[0] is tiny


# ── openrouter_engine ───────────────────────────────────────────────────────


class FakeResponse:
    status_code = 200
    headers: dict = {}
    text = ""

    def __init__(self, content: str) -> None:
        self._content = content

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_MODEL", "primary/model")
    monkeypatch.setenv("OPENROUTER_FALLBACK_MODEL", "fallback/model")


def test_ocr_payload_has_no_frequency_penalty(monkeypatch, env):
    payloads = []

    def fake_post(url, headers, json, timeout):
        payloads.append(json)
        return FakeResponse('{"extracted_text": "ok"}')

    monkeypatch.setattr(openrouter_engine.requests, "post", fake_post)

    openrouter_engine._call_openrouter(np.zeros((10, 10, 3), np.uint8))

    assert "frequency_penalty" not in payloads[0]
    assert "presence_penalty" not in payloads[0]


def test_call_marks_and_caps_repetition_loop(monkeypatch, env):
    import json as jsonlib

    content = jsonlib.dumps({"extracted_text": LOOP})
    monkeypatch.setattr(
        openrouter_engine.requests,
        "post",
        lambda url, headers, json, timeout: FakeResponse(content),
    )

    result = openrouter_engine._call_openrouter(np.zeros((10, 10, 3), np.uint8))

    assert result["_repetition_loop"] is True
    assert len(result["extracted_text"]) < 60


def _script_reads(monkeypatch, texts_by_label):
    calls: list[str] = []

    def fake_call(img, page_label, timeout_s):
        calls.append(page_label)
        return {"extracted_text": texts_by_label(page_label)}, False, "m"

    monkeypatch.setattr(
        openrouter_engine, "_call_openrouter_with_empty_text_retry", fake_call
    )
    return calls


def test_tall_page_is_read_in_bands(monkeypatch):
    calls = _script_reads(
        monkeypatch, lambda label: BANESE_GOOD if label.endswith("1") else CREA_GOOD
    )

    result, _, _ = openrouter_engine._read_page(_page_with_blocks(), "page_1", 60)

    assert calls == ["page_1_band1", "page_1_band2"]
    assert result["extracted_text"] == BANESE_GOOD.strip() + "\n" + CREA_GOOD.strip()
    assert result["_bands"] == 2
    assert "_quality_issues" not in result


def test_low_quality_page_is_reread_in_finer_bands(monkeypatch):
    calls = _script_reads(
        monkeypatch,
        lambda label: CREA_GOOD if "_quality_" in label else CREA_GARBLED,
    )

    result, _, _ = openrouter_engine._read_page(_page_with_blocks(), "page_1", 60)

    assert calls == [
        "page_1_band1",
        "page_1_band2",
        "page_1_quality_band1",
        "page_1_quality_band2",
        "page_1_quality_band3",
    ]
    assert "09.795.881/0001-59" in result["extracted_text"]
    assert "_quality_issues" not in result
    assert GARBLED_NUMBERS in result["_quality_retry"]["issues_before"]
    assert result["_quality_retry"]["issues_after"] == []


def test_page_still_bad_after_retry_makes_document_incomplete(monkeypatch):
    _script_reads(monkeypatch, lambda label: BANESE_LABELS_ONLY)
    page = _page_with_blocks()
    monkeypatch.setattr(
        openrouter_engine, "iter_pdf_page_images", lambda content, dpi: iter([page])
    )
    engine = openrouter_engine.OpenRouterOCREngine.__new__(
        openrouter_engine.OpenRouterOCREngine
    )

    result = engine._process_image_pdf(b"%PDF", {"mode": "image"})

    completeness = result["_meta"]["completeness"]
    assert completeness["complete"] is False
    assert completeness["pages_low_quality"] == ["page_1"]
    assert completeness["quality_issues"] == {"page_1": [LABELS_ONLY]}
    assert result["_meta"]["pages"][0]["quality_retry"]["issues_after"] == [
        LABELS_ONLY
    ]


def test_quality_retry_respects_document_deadline(monkeypatch):
    calls = _script_reads(monkeypatch, lambda label: BANESE_LABELS_ONLY)
    token = openrouter_engine._document_deadline.set(time.monotonic() + 5)
    try:
        result, _, _ = openrouter_engine._read_page(_page_with_blocks(), "p", 60)
    finally:
        openrouter_engine._document_deadline.reset(token)

    assert len(calls) == 2  # só a primeira leitura
    assert result["_quality_retry"]["skipped"] == "document_deadline"
    assert result["_quality_issues"] == [LABELS_ONLY]


# ── process_document ────────────────────────────────────────────────────────


class FakeEngine:
    def __init__(self, result) -> None:
        self.result = result

    def process(self, file_bytes, metadata):
        return self.result


def _run(monkeypatch, engine_result, engine_name="openrouter"):
    monkeypatch.setattr(process_module, "classify_document", lambda *_: "scanned_image")
    monkeypatch.setattr(
        process_module.engine_resolver, "get_engine", lambda *_: engine_name
    )
    monkeypatch.setattr(
        process_module, "ENGINE_REGISTRY", {engine_name: FakeEngine(engine_result)}
    )
    return process_module.process_document(b"%PDF", "boleto.pdf")


def test_labels_only_text_marked_complete_by_engine_becomes_incomplete(monkeypatch):
    complete = {
        "complete": True,
        "pages_total": 1,
        "pages_failed": [],
        "pages_truncated": [],
        "pages_low_quality": [],
    }
    response = _run(
        monkeypatch,
        {"raw_text": BANESE_LABELS_ONLY, "_meta": {"completeness": complete}},
    )

    assert response["ocr_completeness"] == {
        **complete,
        "complete": False,
        "text_quality_issues": [LABELS_ONLY],
    }


def test_engine_without_completeness_gets_one_when_text_is_bad(monkeypatch):
    response = _run(
        monkeypatch,
        {"raw_text": LOOP, "document_info": {"page_count": 1}, "_meta": {}},
        engine_name="tesseract",
    )

    assert response["ocr_completeness"]["complete"] is False
    assert response["ocr_completeness"]["text_quality_issues"] == [REPETITION_LOOP]


def test_good_text_keeps_engine_completeness(monkeypatch):
    response = _run(monkeypatch, {"raw_text": CREA_GOOD, "_meta": {}}, "tesseract")
    assert response["ocr_completeness"] is None
