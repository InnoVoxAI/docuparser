# =============================================================================
# APPLICATION: application/process_document.py
# =============================================================================
# Serviço principal de orquestração — o coração da aplicação.
#
# Origem: extraído da função route_and_process() de agent/router.py (Fase 5).
# O router.py original permanece intacto para backward compat.
#
# Responsabilidade ÚNICA: orquestrar o fluxo completo de processamento OCR.
# Recebe arquivo, classifica, resolve engine, processa OCR bruto e constrói response.
#
# Fluxo:
#   1. Classificar documento (domain/classifier.py)
#   2. Resolver engine correto (domain/engine_resolver.py)
#   3. Executar OCR (infrastructure/engines/)
#   4. Opcionalmente extrair campos no modo legado
#   5. Calcular posições dos campos no modo legado (se necessário)
#   6. Construir response final
#
# Pattern: Use Case / Application Service
#   Esta é a "porta" principal da aplicação — o ponto de entrada para o domínio.
# =============================================================================

from __future__ import annotations

import logging
import time
from typing import Any

from domain.classifier import (
    classify_document,
    get_engine_preprocessing_hints_for_class,
)
from domain.engine_resolver import resolver as engine_resolver
from infrastructure.engines.base_engine import BaseOCREngine
from infrastructure.engines.deepseek_engine import DeepSeekEngine
from infrastructure.engines.docling_engine import DoclingEngine
from infrastructure.engines.easyocr_engine import EasyOCREngine
from infrastructure.engines.llamaparse_engine import LlamaParseEngine
from infrastructure.engines.openrouter_engine import (
    OpenRouterOCREngine,
    document_budget_seconds,
)
from infrastructure.engines.paddle_engine import PaddleOCREngine
from infrastructure.engines.tesseract_engine import TesseractEngine
from infrastructure.engines.trocr_engine import TrOCREngine
from infrastructure.fallback.fallback_handler import merge_fallback_result
from infrastructure.ocr_quality import assess_ocr_text
from infrastructure.pdf_pages import ScannedPdfTooLargeError

logger = logging.getLogger(__name__)

# Abaixo disso, texto do Docling é tratado como camada textual residual
# (ex: só cabeçalho/rodapé em volta de uma imagem) e dispara OCR por imagem.
DOCLING_MIN_CHARS_PER_PAGE = 300

# Registry de engines disponíveis — lazy loading para evitar falhas de import
ENGINE_REGISTRY: dict[str, BaseOCREngine] = {}


def _register_engine(name: str, engine_class):
    """Registra um engine de forma lazy, tratando erros de dependências."""
    try:
        ENGINE_REGISTRY[name] = engine_class()
        logger.info(f"Engine '{name}' registrado com sucesso")
    except Exception as e:
        logger.warning(f"Engine '{name}' não pôde ser registrado: {e}")
        # Engine fica indisponível mas não quebra a aplicação


# Registrar engines disponíveis
_register_engine("deepseek", lambda: DeepSeekEngine())
_register_engine("docling", lambda: DoclingEngine())
_register_engine("easyocr", lambda: EasyOCREngine())
_register_engine("llamaparse", lambda: LlamaParseEngine())
_register_engine("openrouter", lambda: OpenRouterOCREngine())
_register_engine("paddle", lambda: PaddleOCREngine())
_register_engine("tesseract", lambda: TesseractEngine())
_register_engine("trocr", lambda: TrOCREngine())


def _apply_text_quality(
    ocr_completeness: dict[str, Any] | None,
    raw_text: str,
    page_count: int,
    filename: str,
    engine_name: str,
) -> dict[str, Any] | None:
    """Confere o texto final, de qualquer engine, contra só-rótulos e laço.

    O engine pode ter dado o texto como completo (sem erro, sem truncamento)
    quando ele só tem os rótulos do boleto, dígitos trocados por letras ou um
    laço de repetição. Nesses casos a completude passa a `complete=False`, com
    os problemas em `text_quality_issues`. Sem problema, nada muda (inclusive o
    None dos engines que não medem completude).
    """
    issues = assess_ocr_text(raw_text)
    if not issues:
        return ocr_completeness
    logger.warning(
        "ocr_text_low_quality filename=%s engine=%s issues=%s",
        filename,
        engine_name,
        ",".join(issues),
    )
    base = (
        dict(ocr_completeness)
        if isinstance(ocr_completeness, dict)
        else {
            "pages_total": page_count,
            "pages_failed": [],
            "pages_truncated": [],
            "pages_low_quality": [],
        }
    )
    base["complete"] = False
    base["text_quality_issues"] = issues
    return base


def process_document(
    file_bytes: bytes,
    filename: str,
    selected_engine: str | None = None,
    timeout_s: int = 120,
    legacy_extraction: bool = False,
) -> dict[str, Any]:
    """
    Serviço principal: processa um documento através do pipeline OCR completo.

    Args:
        file_bytes:      Bytes do arquivo (PDF ou imagem)
        filename:        Nome original do arquivo
        selected_engine: Override opcional do engine (None = automático)
        timeout_s:       Timeout para operações HTTP (engines externos)
        legacy_extraction: Mantém extração estruturada antiga quando explicitamente solicitada

    Returns:
        Dict estruturado com texto bruto de OCR e metadados
    """
    start_time = time.time()
    # Prazo do pedido para os retries do OpenRouter (AR-89), contado desde a
    # chegada: no fallback por texto escasso o Docling já gastou parte dele.
    deadline_monotonic = time.monotonic() + document_budget_seconds()
    logger.info(f"Processando documento: {filename} ({len(file_bytes)} bytes)")

    # ──────────────────────────────────────────────────────────────────────────
    # 1. CLASSIFICAR DOCUMENTO (Domain)
    # ──────────────────────────────────────────────────────────────────────────
    try:
        doc_type = classify_document(filename, file_bytes)
        logger.info(f"Documento classificado como: {doc_type}")
    except Exception as e:
        logger.error(f"Erro na classificação: {e}")
        doc_type = "scanned_image"  # fallback seguro

    # ──────────────────────────────────────────────────────────────────────────
    # 2. RESOLVER ENGINE (Domain)
    # ──────────────────────────────────────────────────────────────────────────
    try:
        engine_name = engine_resolver.get_engine(doc_type, selected_engine)
        engine = ENGINE_REGISTRY.get(engine_name)
        if not engine:
            raise ValueError(f"Engine '{engine_name}' não encontrado no registry")
        logger.info(f"Engine selecionado: {engine_name}")
    except Exception as e:
        logger.error(f"Erro na resolução de engine: {e}")
        engine = ENGINE_REGISTRY["tesseract"]  # fallback mais seguro
        engine_name = "tesseract"

    classification_engine_preprocessing_hints = (
        get_engine_preprocessing_hints_for_class(doc_type)
    )
    preprocessing_hint = classification_engine_preprocessing_hints.get(engine_name, "")

    # ──────────────────────────────────────────────────────────────────────────
    # 3. EXECUTAR OCR (Infrastructure)
    # ──────────────────────────────────────────────────────────────────────────
    try:
        metadata = {
            "doc_type": doc_type,
            "filename": filename,
            "timeout_s": timeout_s,
            "deadline_monotonic": deadline_monotonic,
        }
        ocr_result = engine.process(file_bytes, metadata)
        logger.info(f"OCR executado com sucesso pelo engine: {engine_name}")
    except ScannedPdfTooLargeError:
        # Limite de páginas (AR-37): o fallback esbarraria no mesmo limite.
        raise
    except Exception as e:
        logger.error(f"Erro no OCR com engine {engine_name}: {e}")
        # Tentar fallback se disponível. O resultado primário pode não existir
        # quando o engine falha antes de retornar qualquer payload.
        fallback_engine_name = "tesseract" if engine_name != "tesseract" else "easyocr"
        if fallback_engine_name in ENGINE_REGISTRY:
            try:
                logger.info(f"Tentando fallback com engine: {fallback_engine_name}")
                fallback_engine = ENGINE_REGISTRY[fallback_engine_name]
                fallback_result = fallback_engine.process(file_bytes, metadata)
                primary_result = {
                    "raw_text": "",
                    "_meta": {
                        "error": str(e),
                        "failed_engine": engine_name,
                    },
                }
                ocr_result = merge_fallback_result(
                    primary_result,
                    fallback_result,
                    engine_name,
                    fallback_engine_name,
                )
                engine_name = f"{engine_name}_with_{fallback_engine_name}_fallback"
            except Exception as fallback_e:
                logger.error(f"Fallback também falhou: {fallback_e}")
                raise e
        else:
            raise e

    # ──────────────────────────────────────────────────────────────────────────
    # 3.5 FALLBACK POR TEXTO ESCASSO (DoclingEngine em PDF sem camada textual útil)
    # ──────────────────────────────────────────────────────────────────────────
    # DoclingEngine sinaliza fallback_recommended quando o texto do PDF é pobre.
    # Isso acontece quando o PDF é uma imagem escaneada sem camada de texto digital,
    # ou quando o conteúdo principal é uma imagem embutida e a camada textual só
    # tem cabeçalho/rodapé. O classificador pode ter rotulado o arquivo como
    # digital_pdf por conta de características visuais (linhas de tabela), mas
    # sem texto suficiente precisamos tentar um engine de OCR por imagem.
    engine_meta = ocr_result.get("_meta", {})
    page_count = (ocr_result.get("document_info") or {}).get("page_count") or 1
    docling_chars = len(ocr_result.get("raw_text", "").strip())
    if (
        engine_name == "docling"
        and engine_meta.get("fallback_recommended")
        and docling_chars < DOCLING_MIN_CHARS_PER_PAGE * page_count
    ):
        image_fallback_name = (
            "openrouter" if "openrouter" in ENGINE_REGISTRY else "tesseract"
        )
        if image_fallback_name in ENGINE_REGISTRY:
            try:
                logger.info(
                    f"DoclingEngine retornou texto escasso ({docling_chars} chars) com fallback_recommended=True; "
                    f"ativando fallback com engine de imagem: {image_fallback_name}"
                )
                image_fallback_engine = ENGINE_REGISTRY[image_fallback_name]
                fallback_metadata = {**metadata, "doc_type": "scanned_image"}
                fallback_result = image_fallback_engine.process(
                    file_bytes, fallback_metadata
                )
                ocr_result = merge_fallback_result(
                    ocr_result,
                    fallback_result,
                    engine_name,
                    image_fallback_name,
                )
                engine_name = f"docling_with_{image_fallback_name}_fallback"
                doc_type = "scanned_image"
                fallback_completeness = (fallback_result.get("_meta") or {}).get(
                    "completeness"
                ) or {}
                logger.info(
                    "Fallback por texto escasso concluído: engine=%s texto_substituido=%s "
                    "completo=%s paginas_com_falha=%s paginas_truncadas=%s",
                    engine_name,
                    (ocr_result.get("_meta") or {}).get("fallback_raw_text_replaced"),
                    fallback_completeness.get("complete", "n/a"),
                    ",".join(fallback_completeness.get("pages_failed") or []) or "-",
                    ",".join(fallback_completeness.get("pages_truncated") or []) or "-",
                )
            except ScannedPdfTooLargeError:
                # PDF sem texto útil e grande demais para o OCR por imagem (AR-37):
                # falha clara em vez de devolver o texto escasso do Docling.
                raise
            except Exception as fallback_e:
                logger.warning(f"Fallback por texto escasso falhou: {fallback_e}")

    field_positions = {}

    # Completude do texto (AR-89): só vale se o texto devolvido é o do engine que a
    # mediu. Num fallback que não substituiu o texto, ela fala de outro texto.
    final_meta = ocr_result.get("_meta") or {}
    ocr_completeness = final_meta.get("completeness")
    if final_meta.get("fallback_triggered") and not final_meta.get(
        "fallback_raw_text_replaced"
    ):
        ocr_completeness = None
    ocr_completeness = _apply_text_quality(
        ocr_completeness,
        ocr_result.get("raw_text", ""),
        page_count=(ocr_result.get("document_info") or {}).get("page_count")
        or page_count,
        filename=filename,
        engine_name=engine_name,
    )

    # ──────────────────────────────────────────────────────────────────────────
    # 6. CONSTRUIR RESPONSE FINAL
    # ──────────────────────────────────────────────────────────────────────────
    processing_time = time.time() - start_time

    response = {
        "fields": {},
        "field_positions": field_positions,
        "final_score": 0.0,
        "field_confidence": {},
        "low_confidence_fields": [],
        "raw_text": ocr_result.get("raw_text", ""),
        "raw_text_fallback": ocr_result.get("raw_text_fallback", ""),
        "raw_text_formatted": ocr_result.get("raw_text_formatted", ""),
        "document_type": doc_type,
        "engine_used": engine_name,
        "ocr_completeness": ocr_completeness,
        "preprocessing_hint": preprocessing_hint,
        "classification_engine_preprocessing_hints": classification_engine_preprocessing_hints,
        "processing_time_seconds": round(processing_time, 2),
        "filename": filename,
        "semantic_extraction_enabled": False,
        "document_info": ocr_result.get("document_info", {}),
        "entities": ocr_result.get("entities", {}),
        "tables": ocr_result.get("tables", []),
        "totals": ocr_result.get("totals", {}),
        "debug": {
            "classification": doc_type,
            "engine_used": engine_name,
            "preprocessing_hint": preprocessing_hint,
            "classification_engine_preprocessing_hints": classification_engine_preprocessing_hints,
            "engine_meta": ocr_result.get("_meta", {}),
        },
    }

    logger.info(f"Processamento concluído em {processing_time:.2f}s")
    return response
