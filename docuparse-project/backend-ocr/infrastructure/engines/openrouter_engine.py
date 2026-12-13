"""OpenRouter OCR engine — adapted from scripts/ocr_openrouter_pipeline.py.

Works with bytes (no file-path dependency) so it fits the backend-ocr
engine interface. Flow mirrors the original script:

  PDF with text layer  → Docling (DoclingEngine) → raw_text
  PDF as image         → render pages → OpenRouter vision LLM → raw_text
  Image file           → OpenRouter vision LLM → raw_text

Environment variables required for the vision path:
  OPENROUTER_API_KEY   — Bearer token
  OPENROUTER_MODEL     — e.g. "google/gemini-flash-1.5"

Optional:
  OPENROUTER_BASE_URL  (default https://openrouter.ai/api/v1)
  OPENROUTER_FALLBACK_MODEL (default qwen/qwen2.5-vl-72b-instruct)
  OPENROUTER_SITE_URL
  OPENROUTER_APP_NAME

# =============================================================================
# INFRASTRUCTURE: infrastructure/engines/openrouter_engine.py
# =============================================================================
# Origem: migrado de engines/openrouter_engine.py (Fase 4 do refactor).
# engines/openrouter_engine.py agora é shim que re-exporta desta localização.
#
# Mudanças em relação ao original:
#   - Herda de BaseOCREngine (contrato comum)
#   - Propriedade name adicionada
#   - process() muda de (content, filename, timeout_s) para (content, metadata)
#     onde metadata pode conter: filename, timeout_s, doc_type
#   - _process_pdf() usa doc_type do metadata quando disponível, evitando
#     dupla classificação (problema P2 do PRD): se doc_type já é known,
#     não é necessário rodar _classify_pdf_bytes() internamente.
# =============================================================================
"""

from __future__ import annotations

import base64
import contextvars
import json
import logging
import os
import random
import re
import time
from typing import Any

import cv2
import fitz  # pymupdf
import numpy as np
import requests

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from infrastructure.engines.base_engine import BaseOCREngine
from infrastructure.ocr_quality import (
    REPETITION_LOOP,
    assess_ocr_text,
    cap_repetition_loops,
)
from infrastructure.page_regions import default_band_count, split_into_regions
from infrastructure.pdf_pages import iter_pdf_page_images

logger = logging.getLogger(__name__)

_DoclingEngine = None  # lazy import to avoid loading Docling at startup


# ── PDF classification ──────────────────────────────────────────────────────


def _classify_pdf_bytes(content: bytes) -> dict[str, Any]:
    """Mirrors classify_pdf() from ocr_openrouter_pipeline.py but uses bytes.
    Usado apenas como fallback quando doc_type não é fornecido via metadata.
    """
    doc = fitz.open(stream=content, filetype="pdf")
    txtblocks = imgblocks = 0
    docfonts: list[str] = []

    for page in doc:
        for block in page.get_text("dict").get("blocks", []):
            btype = block.get("type")
            if btype == 0:
                txtblocks += 1
            elif btype == 1:
                imgblocks += 1
        for font in page.get_fonts():
            fname = font[3]
            if fname not in docfonts:
                docfonts.append(fname)

    nr_pages = len(doc)
    doc.close()

    mode = "text" if txtblocks > 0 and txtblocks >= imgblocks else "image"
    return {
        "nr_pages": nr_pages,
        "txtblocks": txtblocks,
        "imgblocks": imgblocks,
        "docfonts": docfonts,
        "mode": mode,
    }


# ── Text-PDF extraction ─────────────────────────────────────────────────────


def _extract_text_with_docling(content: bytes) -> str:
    """Delegates to the existing DoclingEngine that already handles PDF bytes."""
    global _DoclingEngine
    if _DoclingEngine is None:
        from infrastructure.engines.docling_engine import DoclingEngine

        _DoclingEngine = DoclingEngine

    engine = _DoclingEngine()
    result = engine.process(content)
    return result.get("raw_text") or result.get("raw_text_fallback") or ""


def _extract_text_with_pymupdf(content: bytes) -> str:
    """Fallback: extract text layer directly with PyMuPDF."""
    doc = fitz.open(stream=content, filetype="pdf")
    pages = [(page.get_text("text") or "").strip() for page in doc]
    doc.close()
    return "\n\n".join(t for t in pages if t).strip()


# ── OpenRouter helpers ───────────────────────────────────────────────────────


def _to_data_url(image_bgr: Any, quality: int = 90) -> str:
    ok, encoded = cv2.imencode(
        ".jpg", image_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality]
    )
    if not ok:
        raise RuntimeError("Failed to encode image to JPEG")
    b64 = base64.b64encode(encoded.tobytes()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _extract_text_from_partial_json(text: str) -> str:
    """Recover extracted_text from a JSON string truncated by token-limit mid-value."""
    match = re.search(r'"extracted_text"\s*:\s*"((?:[^"\\]|\\.)*)', text, re.DOTALL)
    if not match:
        return ""
    raw = match.group(1)
    raw = (
        raw.replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace('\\"', '"')
        .replace("\\\\", "\\")
        .replace("\\/", "/")
    )
    return raw.strip()


def _remove_loop_repetitions(text: str, min_phrase: int = 15) -> str:
    """Truncate text at the first looping repetition (≥3 exact consecutive occurrences)."""
    if not text or len(text) < min_phrase * 3:
        return text
    n = len(text)
    for phrase_len in range(min_phrase, n // 3 + 1):
        i = 0
        while i + phrase_len * 3 <= n:
            phrase = text[i : i + phrase_len]
            if (
                text[i + phrase_len : i + phrase_len * 2] == phrase
                and text[i + phrase_len * 2 : i + phrase_len * 3] == phrase
            ):
                return text[: i + phrase_len].rstrip(", \n")
            i += 1
    return text


def _parse_llm_json(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].strip().lstrip("`").strip() in ("json", ""):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError as e:
        logger.debug("Failed to parse JSON: %s", e)
    extracted = _extract_text_from_partial_json(stripped)
    if extracted:
        logger.warning(
            "LLM response truncated (token limit?); recovered %d chars of partial text",
            len(extracted),
        )
        return {"extracted_text": extracted, "_truncated": True}
    return {"parse_error": True, "raw_output": text}


def _text_from_key_values(result: dict[str, Any]) -> str:
    key_values = result.get("key_values")
    if not isinstance(key_values, list):
        return ""

    lines: list[str] = []
    for item in key_values:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        value = str(item.get("value") or "").strip()
        if key and value:
            lines.append(f"{key}: {value}")
        elif value:
            lines.append(value)
        elif key:
            lines.append(key)

    return "\n".join(lines).strip()


def _extract_ocr_text(result: dict[str, Any]) -> str:
    return str(result.get("extracted_text") or "").strip() or _text_from_key_values(
        result
    )


OPENROUTER_EMPTY_TEXT_FALLBACK_MODEL = "qwen/qwen2.5-vl-72b-instruct"


# ── Retry para erros transitórios (AR-89) ───────────────────────────────────
#
# No smoke de hml da 0.0.17, 6 de 23 páginas voltaram com 429 ("temporarily
# rate-limited upstream") e foram perdidas sem retry. Aqui cada chamada repete
# 429, 5xx de gateway e erro de conexão com backoff (respeitando `Retry-After`),
# sem passar do prazo do documento: o core desiste em 300 s
# (`DOCUPARSE_OCR_TIMEOUT_SECONDS`), e retry depois disso é chamada paga perdida.
# Timeout não repete: cada um já consome `timeout_s` do prazo.

RETRY_MAX_ATTEMPTS_ENV = "OPENROUTER_RETRY_MAX_ATTEMPTS"
DEFAULT_RETRY_MAX_ATTEMPTS = 3
RETRY_MAX_WAIT_ENV = "OPENROUTER_RETRY_MAX_WAIT_SECONDS"
DEFAULT_RETRY_MAX_WAIT_SECONDS = 20.0
DOCUMENT_BUDGET_ENV = "OCR_DOCUMENT_BUDGET_SECONDS"
DEFAULT_DOCUMENT_BUDGET_SECONDS = 270.0

_TRANSIENT_STATUS = frozenset({429, 500, 502, 503, 504})

# Prazo (time.monotonic) do documento em processamento. Fica num ContextVar para
# não mudar a assinatura de _call_openrouter, que os testes substituem.
_document_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "openrouter_document_deadline", default=None
)

_sleep = time.sleep  # substituível nos testes


class OpenRouterHTTPError(RuntimeError):
    """Erro HTTP do OpenRouter (status >= 400 ou corpo `{"error": ...}`)."""

    def __init__(
        self, status_code: int, message: str, retry_after: float | None = None
    ) -> None:
        self.status_code = status_code
        self.retry_after = retry_after
        super().__init__(f"OpenRouter HTTP {status_code}: {message}")

    @property
    def transient(self) -> bool:
        return self.status_code in _TRANSIENT_STATUS


def _env_number(name: str, default: float, cast: type = float) -> Any:
    raw = os.getenv(name, "").strip()
    if not raw:
        return cast(default)
    try:
        value = cast(raw)
    except ValueError:
        value = None
    if value is None or value <= 0:
        logger.warning("%s inválido (%r); usando o padrão %s", name, raw, default)
        return cast(default)
    return value


def retry_max_attempts() -> int:
    return _env_number(RETRY_MAX_ATTEMPTS_ENV, DEFAULT_RETRY_MAX_ATTEMPTS, int)


def retry_max_wait_seconds() -> float:
    return _env_number(RETRY_MAX_WAIT_ENV, DEFAULT_RETRY_MAX_WAIT_SECONDS)


def document_budget_seconds() -> float:
    return _env_number(DOCUMENT_BUDGET_ENV, DEFAULT_DOCUMENT_BUDGET_SECONDS)


def _parse_retry_after(value: str | None) -> float | None:
    """Só o formato em segundos; a forma HTTP-date cai no backoff padrão."""
    if not value:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


def _post_openrouter(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_s: int,
    page_label: str,
) -> dict[str, Any]:
    """POST com retry para erros transitórios. Devolve o corpo JSON com `choices`."""
    model = payload.get("model")
    max_attempts = retry_max_attempts()
    max_wait = retry_max_wait_seconds()

    attempt = 1
    while True:
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout_s)
            if resp.status_code >= 400:
                raise OpenRouterHTTPError(
                    resp.status_code,
                    resp.text[:400],
                    retry_after=_parse_retry_after(resp.headers.get("Retry-After")),
                )
            body = resp.json()
            if isinstance(body, dict) and body.get("error") and not body.get("choices"):
                # O OpenRouter às vezes devolve 200 com o erro do provedor no corpo.
                error = body["error"] if isinstance(body["error"], dict) else {}
                code = error.get("code")
                raise OpenRouterHTTPError(
                    code if isinstance(code, int) else 502,
                    str(error.get("message") or body["error"])[:400],
                )
            return body
        except (OpenRouterHTTPError, requests.ConnectionError) as exc:
            transient = (
                exc.transient
                if isinstance(exc, OpenRouterHTTPError)
                else not isinstance(exc, requests.Timeout)
            )
            status = getattr(exc, "status_code", "connection_error")
            if not transient or attempt >= max_attempts:
                raise

            retry_after = getattr(exc, "retry_after", None)
            if retry_after is not None:
                if retry_after > max_wait:
                    logger.warning(
                        "openrouter_retry_skipped page=%s model=%s status=%s "
                        "reason=retry_after_too_long retry_after_s=%.1f max_wait_s=%.1f",
                        page_label,
                        model,
                        status,
                        retry_after,
                        max_wait,
                    )
                    raise
                wait = retry_after
            else:
                wait = min(max_wait, 2.0**attempt) + random.uniform(0, 1)

            deadline = _document_deadline.get()
            if deadline is not None and time.monotonic() + wait >= deadline:
                logger.warning(
                    "openrouter_retry_skipped page=%s model=%s status=%s "
                    "reason=document_deadline wait_s=%.1f",
                    page_label,
                    model,
                    status,
                    wait,
                )
                raise

            logger.warning(
                "openrouter_retry page=%s model=%s attempt=%d/%d status=%s wait_s=%.1f",
                page_label,
                model,
                attempt + 1,
                max_attempts,
                status,
                wait,
            )
            _sleep(wait)
            attempt += 1


def _call_openrouter(
    image_bgr: Any,
    page_label: str = "page_1",
    timeout_s: int = 120,
    model_override: str | None = None,
) -> dict[str, Any]:
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    model = (model_override or os.getenv("OPENROUTER_MODEL", "")).strip()
    base_url = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").strip()
    site_url = os.getenv("OPENROUTER_SITE_URL", "").strip()
    app_name = os.getenv("OPENROUTER_APP_NAME", "docuparse-ocr").strip()

    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY not set in environment")
    if not model:
        raise RuntimeError("OPENROUTER_MODEL not set in environment")

    instruction = (
        "Você é um OCR. Extraia fielmente todo o texto visível da imagem, preservando ordem de leitura. "
        "Retorne APENAS JSON válido com este schema: "
        '{"page":"string", "with_handwritten_text":"bool" ,"extracted_text":"string","language":"string","confidence_0_1":"number",'
        '"key_values":[{"key":"string","value":"string"} ]}. '
        '"A variável "with_handwritten_text" deve ser true se houver texto manuscrito, mesmo que o OCR não consiga extrair o conteúdo. '
        "Se não houver texto, retorne extracted_text vazio e confidence_0_1 igual a 0."
    )

    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": 8192,
        # Sem frequency_penalty: num OCR os dígitos se repetem muito, e a
        # penalidade fazia o modelo trocá-los por letras parecidas (0→O, 2→Z,
        # 8→B) e devolver só os rótulos do boleto. Laços são tratados depois da
        # resposta (cap_repetition_loops + releitura em faixas).
        "messages": [
            {"role": "system", "content": "You are a precise OCR extraction engine."},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": instruction},
                    {"type": "text", "text": f"Identificador da página: {page_label}"},
                    {
                        "type": "image_url",
                        "image_url": {"url": _to_data_url(image_bgr)},
                    },
                ],
            },
        ],
    }

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    if site_url:
        headers["HTTP-Referer"] = site_url
    if app_name:
        headers["X-Title"] = app_name

    logger.info("OpenRouter call | page=%s | model=%s", page_label, model)

    url = f"{base_url.rstrip('/')}/chat/completions"
    body = _post_openrouter(url, headers, payload, timeout_s, page_label)
    raw_content = body["choices"][0]["message"]["content"]
    logger.info(
        "OpenRouter response | page=%s | preview=%.400s", page_label, raw_content
    )
    parsed = _parse_llm_json(raw_content)
    if parsed.get("parse_error"):
        logger.warning(
            "OpenRouter response could not be parsed as JSON | page=%s | raw=%.600s",
            page_label,
            raw_content,
        )
    else:
        extracted = parsed.get("extracted_text") or ""
        if extracted:
            capped, loops = cap_repetition_loops(extracted)
            cleaned = _remove_loop_repetitions(capped)
            if cleaned != extracted:
                logger.info(
                    "OpenRouter loop removed | page=%s | before=%d chars | after=%d chars",
                    page_label,
                    len(extracted),
                    len(cleaned),
                )
                parsed["extracted_text"] = cleaned
                # O texto depois do laço se perdeu: a página não está completa.
                parsed["_repetition_loop"] = True
    return parsed


def _empty_text_fallback_model() -> str:
    return os.getenv(
        "OPENROUTER_FALLBACK_MODEL", OPENROUTER_EMPTY_TEXT_FALLBACK_MODEL
    ).strip()


_NO_IMAGE_SUPPORT_MARKERS = (
    "no endpoints found that support image input",
    "does not support image",
    "vision not supported",
)


def _is_no_image_support_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(marker in msg for marker in _NO_IMAGE_SUPPORT_MARKERS)


def _call_openrouter_with_empty_text_retry(
    image_bgr: Any,
    page_label: str,
    timeout_s: int,
) -> tuple[dict[str, Any], bool, str]:
    primary_model = os.getenv("OPENROUTER_MODEL", "").strip()

    try:
        result = _call_openrouter(image_bgr, page_label=page_label, timeout_s=timeout_s)
    except RuntimeError as exc:
        if _is_no_image_support_error(exc):
            reason = "primary_model_no_image_support"
        elif isinstance(exc, OpenRouterHTTPError) and exc.transient:
            # Retries do primário esgotados (AR-89): o rate limit costuma ser do
            # provedor daquele modelo, então outro modelo tem chance de responder.
            reason = "primary_model_transient_error"
        else:
            raise
        fallback_model = _empty_text_fallback_model()
        if not fallback_model or fallback_model == primary_model:
            raise
        logger.warning(
            "Primary model %s failed (%s: %s); retrying page=%s with fallback model=%s",
            primary_model,
            reason,
            exc,
            page_label,
            fallback_model,
        )
        fallback_result = _call_openrouter(
            image_bgr,
            page_label=f"{page_label}_retry",
            timeout_s=timeout_s,
            model_override=fallback_model,
        )
        fallback_result["_fallback_from_model"] = primary_model
        fallback_result["_fallback_model"] = fallback_model
        fallback_result["_fallback_reason"] = reason
        return fallback_result, True, fallback_model

    if _extract_ocr_text(result):
        return result, False, primary_model

    fallback_model = _empty_text_fallback_model()
    if not fallback_model or fallback_model == primary_model:
        return result, False, primary_model

    logger.warning(
        "OpenRouter returned empty OCR text; retrying page=%s with fallback model=%s",
        page_label,
        fallback_model,
    )
    try:
        fallback_result = _call_openrouter(
            image_bgr,
            page_label=f"{page_label}_retry",
            timeout_s=timeout_s,
            model_override=fallback_model,
        )
    except RuntimeError as exc:
        # Sem confirmação do segundo modelo, a página não pode ser dada como vazia
        # (AR-89): fica o resultado do primário, marcado para a completude.
        logger.warning(
            "Fallback model %s failed for empty page=%s: %s",
            fallback_model,
            page_label,
            exc,
        )
        result["_empty_text_retry"] = {
            "fallback_model": fallback_model,
            "fallback_returned_text": False,
            "fallback_error": str(exc)[:300],
        }
        return result, True, primary_model
    if _extract_ocr_text(fallback_result):
        fallback_result["_fallback_from_model"] = primary_model
        fallback_result["_fallback_model"] = fallback_model
        return fallback_result, True, fallback_model

    result["_empty_text_retry"] = {
        "fallback_model": fallback_model,
        "fallback_returned_text": False,
    }
    return result, True, primary_model


def _fallback_error_field(result: dict[str, Any]) -> dict[str, Any]:
    retry_info = result.get("_empty_text_retry")
    if isinstance(retry_info, dict) and retry_info.get("fallback_error"):
        return {"fallback_error": retry_info["fallback_error"]}
    return {}


# ── Leitura da página em faixas e releitura por qualidade ───────────────────
#
# A página vai em faixas (infrastructure/page_regions.py): inteira, o modelo
# pulava a coluna da esquerda do boleto do CREA-PE. Se o texto ainda sair ruim
# (só rótulos, laço, dígitos trocados por letras; infrastructure/ocr_quality.py),
# a página é relida uma vez em faixas mais finas, se o prazo do documento
# permitir. Fica a leitura com menos problemas; os que sobrarem vão para a
# completude como página de baixa qualidade.

QUALITY_RETRY_MIN_REMAINING_SECONDS = 60.0


def _merge_region_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Junta as respostas das faixas numa resposta de página."""
    texts: list[str] = []
    parse_errors: list[str] = []
    for index, result in enumerate(results, start=1):
        if result.get("parse_error"):
            parse_errors.append(
                f"band_{index}: {str(result.get('raw_output', ''))[:200]}"
            )
            continue
        text = _extract_ocr_text(result)
        if text:
            texts.append(text)

    confidences = [
        r["confidence_0_1"]
        for r in results
        if isinstance(r.get("confidence_0_1"), (int, float))
    ]
    merged: dict[str, Any] = {
        "extracted_text": "\n".join(texts),
        "confidence_0_1": min(confidences) if confidences else None,
        "with_handwritten_text": any(r.get("with_handwritten_text") for r in results),
    }
    if any(r.get("_truncated") for r in results):
        merged["_truncated"] = True
    if any(r.get("_repetition_loop") for r in results):
        merged["_repetition_loop"] = True
    if parse_errors:
        merged["_region_parse_errors"] = parse_errors
    for result in results:
        if _fallback_error_field(result):
            merged["_empty_text_retry"] = result["_empty_text_retry"]
            break
    for result in results:
        if result.get("_fallback_model"):
            merged["_fallback_model"] = result["_fallback_model"]
            break
    return merged


def _read_regions(
    regions: list[Any], page_label: str, timeout_s: int
) -> tuple[dict[str, Any], bool, str]:
    if len(regions) == 1:
        return _call_openrouter_with_empty_text_retry(
            regions[0], page_label=page_label, timeout_s=timeout_s
        )
    results: list[dict[str, Any]] = []
    retried_any = False
    model_used = ""
    for index, region in enumerate(regions, start=1):
        result, retried, model = _call_openrouter_with_empty_text_retry(
            region, page_label=f"{page_label}_band{index}", timeout_s=timeout_s
        )
        results.append(result)
        retried_any = retried_any or retried
        model_used = model_used or model
    return _merge_region_results(results), retried_any, model_used


def _quality_issues(result: dict[str, Any]) -> list[str]:
    issues = assess_ocr_text(_extract_ocr_text(result))
    if result.get("_repetition_loop") and REPETITION_LOOP not in issues:
        issues.append(REPETITION_LOOP)
    return issues


def _has_time_for_quality_retry() -> bool:
    deadline = _document_deadline.get()
    if deadline is None:
        return True
    return deadline - time.monotonic() >= QUALITY_RETRY_MIN_REMAINING_SECONDS


def _read_page(
    image_bgr: Any, page_label: str, timeout_s: int
) -> tuple[dict[str, Any], bool, str]:
    """Lê uma página: em faixas, com uma releitura se o texto sair ruim.

    O resultado leva `_bands` e, quando houver, `_quality_issues` (problemas que
    sobraram) e `_quality_retry` (o que a releitura tentou).
    """
    first_bands = default_band_count(image_bgr)
    regions = split_into_regions(image_bgr, first_bands)
    result, retried, model_used = _read_regions(regions, page_label, timeout_s)
    result["_bands"] = len(regions)
    if result.get("parse_error"):
        return result, retried, model_used

    issues = _quality_issues(result)
    if not issues:
        return result, retried, model_used

    retry_info: dict[str, Any] = {"issues_before": issues}
    retry_regions = split_into_regions(image_bgr, max(2, len(regions) + 1))
    if len(retry_regions) <= len(regions):
        retry_info["skipped"] = "no_finer_split"
    elif not _has_time_for_quality_retry():
        retry_info["skipped"] = "document_deadline"
    else:
        logger.warning(
            "openrouter_quality_retry page=%s issues=%s bands=%d->%d",
            page_label,
            ",".join(issues),
            len(regions),
            len(retry_regions),
        )
        try:
            retry_result, retry_retried, retry_model = _read_regions(
                retry_regions, f"{page_label}_quality", timeout_s
            )
        except Exception as exc:  # a primeira leitura continua valendo
            logger.warning(
                "openrouter_quality_retry_failed page=%s error=%s", page_label, exc
            )
            retry_info["error"] = str(exc)[:300]
        else:
            retry_issues = (
                ["parse_error"]
                if retry_result.get("parse_error")
                else _quality_issues(retry_result)
            )
            retry_info["bands"] = len(retry_regions)
            retry_info["issues_after"] = retry_issues
            if not retry_result.get("parse_error") and len(retry_issues) < len(
                issues
            ):
                retry_result["_bands"] = len(retry_regions)
                result, retried, model_used = (
                    retry_result,
                    retried or retry_retried,
                    retry_model or model_used,
                )
                issues = retry_issues

    result["_quality_retry"] = retry_info
    if issues:
        result["_quality_issues"] = issues
        logger.warning(
            "openrouter_low_quality_text page=%s issues=%s",
            page_label,
            ",".join(issues),
        )
    return result, retried, model_used


def _page_status_fields(result: dict[str, Any]) -> dict[str, Any]:
    """Campos de status da página que a completude lê."""
    return {
        **({"truncated": True} if result.get("_truncated") else {}),
        **_fallback_error_field(result),
        **(
            {"region_parse_errors": result["_region_parse_errors"]}
            if result.get("_region_parse_errors")
            else {}
        ),
        **(
            {"quality_issues": result["_quality_issues"]}
            if result.get("_quality_issues")
            else {}
        ),
        **(
            {"quality_retry": result["_quality_retry"]}
            if result.get("_quality_retry")
            else {}
        ),
        **({"bands": result["_bands"]} if result.get("_bands") else {}),
    }


def _completeness(page_results: list[dict[str, Any]]) -> dict[str, Any]:
    """Resumo de completude do texto (AR-89).

    Falha: erro na chamada, JSON ilegível (da página ou de uma faixa), ou página
    vazia no primário sem confirmação do modelo de fallback (que falhou). Página
    vazia confirmada pelos dois modelos conta como página em branco, não como
    falha. Baixa qualidade: texto que voltou, mas só com rótulos, em laço ou com
    dígitos trocados por letras (infrastructure/ocr_quality.py).
    """
    failed = [
        r["page"]
        for r in page_results
        if r.get("error")
        or r.get("parse_error")
        or r.get("fallback_error")
        or r.get("region_parse_errors")
    ]
    truncated = [r["page"] for r in page_results if r.get("truncated")]
    low_quality = [r["page"] for r in page_results if r.get("quality_issues")]
    completeness: dict[str, Any] = {
        "complete": not failed and not truncated and not low_quality,
        "pages_total": len(page_results),
        "pages_failed": failed,
        "pages_truncated": truncated,
        "pages_low_quality": low_quality,
    }
    if low_quality:
        completeness["quality_issues"] = {
            r["page"]: r["quality_issues"]
            for r in page_results
            if r.get("quality_issues")
        }
    return completeness


# ── Engine class ─────────────────────────────────────────────────────────────


class OpenRouterOCREngine(BaseOCREngine):
    """
    Primary OCR engine for the backend-ocr pipeline.

    Decision tree (mirrors ocr_openrouter_pipeline.py):
      PDF  + text layer  → Docling  (fallback: PyMuPDF)
      PDF  + image only  → render pages → OpenRouter vision
      Image file         → OpenRouter vision

    Quando metadata["doc_type"] é fornecido pelo domain/classifier, a classificação
    interna (_classify_pdf_bytes) é dispensada — evita trabalho duplicado (P2 do PRD).
    """

    @property
    def name(self) -> str:
        return "openrouter"

    def process(
        self, content: bytes, metadata: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """
        Args:
            content:  Bytes do arquivo (imagem ou PDF).
            metadata: Metadados opcionais. Chaves relevantes:
                        - doc_type: str  — quando 'digital_pdf' ou 'scanned_image',
                          dispensa a classificação interna do PDF.
                        - filename: str  — nome original do arquivo.
                        - timeout_s: int — timeout HTTP (padrão: 120s).
                        - deadline_monotonic: float — prazo do pedido em
                          time.monotonic(); sem ele, agora + OCR_DOCUMENT_BUDGET_SECONDS.
        """
        meta = metadata or {}
        deadline = meta.get("deadline_monotonic")
        if not isinstance(deadline, (int, float)):
            deadline = time.monotonic() + document_budget_seconds()
        token = _document_deadline.set(float(deadline))
        try:
            return self._process(content, meta)
        finally:
            _document_deadline.reset(token)

    def _process(self, content: bytes, meta: dict[str, Any]) -> dict[str, Any]:
        filename = str(meta.get("filename", ""))
        timeout_s = int(meta.get("timeout_s", 120))
        doc_type = meta.get("doc_type")

        try:
            suffix = (
                filename.lower().rsplit(".", maxsplit=1)[-1] if "." in filename else ""
            )
            is_pdf = suffix == "pdf" or content[:4] == b"%PDF"

            if is_pdf:
                return self._process_pdf(
                    content, doc_type=doc_type, timeout_s=timeout_s
                )
            return self._process_image(content, timeout_s=timeout_s)

        except (ValueError, requests.RequestException, OSError) as exc:
            logger.error("OpenRouterOCREngine error: %s", exc)
            return {
                "raw_text": "",
                "raw_text_fallback": f"Failed to process with openrouter: {exc}",
                "document_info": {},
                "entities": {},
                "tables": [],
                "totals": {},
                "_meta": {"engine": "openrouter", "error": str(exc)},
            }

    # ── PDF ──────────────────────────────────────────────────────────────────

    def _process_pdf(
        self, content: bytes, doc_type: str | None = None, timeout_s: int = 120
    ) -> dict[str, Any]:
        # Usa doc_type do domain/classifier quando disponível, evitando classificação dupla (P2).
        # doc_type "digital_pdf" → PDF tem camada de texto → usar Docling.
        # doc_type "scanned_image" → PDF é só imagem → renderizar e enviar ao OpenRouter.
        # doc_type None/unknown → classificar internamente (caminho de compatibilidade).
        if doc_type == "digital_pdf":
            pdf_class = {
                "mode": "text",
                "nr_pages": None,
                "txtblocks": -1,
                "imgblocks": -1,
                "docfonts": [],
            }
        elif doc_type in {"scanned_image", "handwritten_complex"}:
            pdf_class = {
                "mode": "image",
                "nr_pages": None,
                "txtblocks": 0,
                "imgblocks": -1,
                "docfonts": [],
            }
        else:
            pdf_class = _classify_pdf_bytes(content)
            logger.info("OpenRouter PDF classificação interna: %s", pdf_class)

        logger.info(
            "OpenRouter PDF mode: %s (doc_type=%s)", pdf_class["mode"], doc_type
        )

        if pdf_class["mode"] == "text":
            return self._process_text_pdf(content, pdf_class)

        return self._process_image_pdf(content, pdf_class, timeout_s=timeout_s)

    def _process_text_pdf(
        self, content: bytes, pdf_class: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            text = _extract_text_with_docling(content)
            engine_used = "docling"
        except (
            AttributeError,
            ImportError,
            KeyError,
            LookupError,
            ModuleNotFoundError,
            OSError,
            requests.RequestException,
            RuntimeError,
            TypeError,
            ValueError,
        ) as exc:
            logger.warning("Docling failed (%s). Falling back to PyMuPDF.", exc)
            text = _extract_text_with_pymupdf(content)
            engine_used = "pymupdf"

        return {
            "raw_text": text,
            "raw_text_fallback": text,
            "document_info": {},
            "entities": {},
            "tables": [],
            "totals": {},
            "_meta": {
                "engine": engine_used,
                "pipeline": "text-extraction",
                "pdf_classification": pdf_class,
            },
        }

    def _process_image_pdf(
        self, content: bytes, pdf_class: dict[str, Any], timeout_s: int = 120
    ) -> dict[str, Any]:
        # Uma página por vez (AR-37); levanta ScannedPdfTooLargeError acima do limite.
        images = iter_pdf_page_images(content, dpi=300)
        texts: list[str] = []
        page_results: list[dict[str, Any]] = []
        page_errors: list[str] = []
        api_model = os.getenv("OPENROUTER_MODEL", "")

        for i, img in enumerate(images, start=1):
            label = f"page_{i}"
            try:
                result, retried_empty_text, model_used = _read_page(
                    img, page_label=label, timeout_s=timeout_s
                )
                if result.get("parse_error"):
                    err_msg = f"JSON parse error — raw: {str(result.get('raw_output', ''))[:300]}"
                    logger.warning("OpenRouter parse_error for %s: %s", label, err_msg)
                    page_errors.append(f"{label}: {err_msg}")
                    page_text = ""
                else:
                    page_text = _extract_ocr_text(result)
                    if result.get("_truncated"):
                        logger.warning(
                            "OpenRouter %s: response was truncated — extracted %d chars (partial)",
                            label,
                            len(page_text),
                        )
                texts.append(page_text)
                page_results.append(
                    {
                        "page": label,
                        "text": page_text,
                        "confidence": result.get("confidence_0_1"),
                        "with_handwritten_text": result.get("with_handwritten_text"),
                        "model_used": model_used,
                        "empty_text_retry": retried_empty_text,
                        **_page_status_fields(result),
                        **(
                            {"parse_error": result.get("raw_output", "")[:200]}
                            if result.get("parse_error")
                            else {}
                        ),
                    }
                )
                logger.info("OpenRouter %s: %d chars", label, len(page_text))
            except Exception as exc:
                logger.warning(
                    "OpenRouter failed for %s: %s", label, exc, exc_info=True
                )
                page_errors.append(f"{label}: {exc}")
                page_results.append({"page": label, "error": str(exc)})

        merged = "\n\n".join(t for t in texts if t).strip()
        confs = [
            r["confidence"]
            for r in page_results
            if isinstance(r.get("confidence"), (int, float))
        ]
        avg_conf = round(sum(confs) / len(confs) * 100, 2) if confs else None
        has_handwritten = any(
            r.get("with_handwritten_text") for r in page_results if not r.get("error")
        )

        if not merged and page_errors:
            fallback_msg = "OpenRouter errors: " + "; ".join(page_errors)
        else:
            fallback_msg = merged or "OpenRouter did not extract text from image PDF."

        completeness = _completeness(page_results)
        if not completeness["complete"]:
            logger.warning(
                "openrouter_ocr_incomplete pages_total=%d pages_failed=%s "
                "pages_truncated=%s pages_low_quality=%s",
                completeness["pages_total"],
                ",".join(completeness["pages_failed"]) or "-",
                ",".join(completeness["pages_truncated"]) or "-",
                ",".join(completeness["pages_low_quality"]) or "-",
            )

        return {
            "raw_text": merged,
            "raw_text_fallback": fallback_msg,
            "document_info": {},
            "entities": {},
            "tables": [],
            "totals": {},
            "_meta": {
                "engine": "openrouter",
                "model": api_model,
                "pipeline": "openrouter-ocr",
                "avg_confidence": avg_conf,
                "with_handwritten_text": has_handwritten,
                "pdf_classification": pdf_class,
                "pages": page_results,
                "completeness": completeness,
            },
        }

    # ── Image ─────────────────────────────────────────────────────────────────

    def _process_image(self, content: bytes, timeout_s: int = 120) -> dict[str, Any]:
        nparr = np.frombuffer(content, np.uint8)
        image_bgr = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        if image_bgr is None:
            raise RuntimeError("Could not decode image from bytes")

        api_model = os.getenv("OPENROUTER_MODEL", "")
        result, retried_empty_text, model_used = _read_page(
            image_bgr, page_label="image_1", timeout_s=timeout_s
        )
        text = _extract_ocr_text(result)
        completeness = _completeness(
            [
                {
                    "page": "image_1",
                    **({"parse_error": True} if result.get("parse_error") else {}),
                    **_page_status_fields(result),
                }
            ]
        )
        confidence = result.get("confidence_0_1")
        avg_conf = (
            round(confidence * 100, 2) if isinstance(confidence, (int, float)) else None
        )

        return {
            "raw_text": text,
            "raw_text_fallback": text or "OpenRouter did not extract text from image.",
            "document_info": {},
            "entities": {},
            "tables": [],
            "totals": {},
            "_meta": {
                "engine": "openrouter",
                "model": model_used or api_model,
                "primary_model": api_model,
                "empty_text_retry": retried_empty_text,
                **(
                    {"fallback_model": result.get("_fallback_model")}
                    if result.get("_fallback_model")
                    else {}
                ),
                "pipeline": "openrouter-ocr",
                "avg_confidence": avg_conf,
                "with_handwritten_text": result.get("with_handwritten_text"),
                "result": result,
                "completeness": completeness,
            },
        }
