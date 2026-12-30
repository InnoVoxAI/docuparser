"""Qualidade do texto devolvido pelo OCR (AR-89, boletos Banese e CREA-PE).

Um texto pode voltar sem erro e sem truncamento e mesmo assim não servir: o
modelo de visão devolveu só os rótulos do boleto (Vencimento, Nosso número,
Valor) sem os valores, trocou dígitos por letras parecidas (0→O, 2→Z, 8→B) ou
entrou em laço repetindo o mesmo trecho até acabar o `max_tokens`. Nesses casos
a completude não pode dizer `complete=true`.

`assess_ocr_text` devolve a lista de problemas encontrados (vazia quando o texto
parece bom). `cap_repetition_loops` corta o laço, deixando uma ocorrência só.
"""

from __future__ import annotations

import re

LABELS_ONLY = "labels_only"
REPETITION_LOOP = "repetition_loop"
GARBLED_NUMBERS = "garbled_numbers"

# ── Laço de repetição ────────────────────────────────────────────────────────
# Um trecho de 2 a 80 caracteres repetido pelo menos 8 vezes seguidas, somando
# 200+ caracteres. Os limites altos deixam passar tabelas legítimas (12 meses de
# "R$ 0,00 | " somam 120 caracteres); o laço real do modelo roda até o fim do
# max_tokens, com milhares de caracteres.
_LOOP_RE = re.compile(r"(.{2,80}?)\1{7,}", re.DOTALL)
_MIN_LOOP_CHARS = 200


def _is_meaningful_unit(unit: str) -> bool:
    """Exclui pontilhados e réguas ("....", "-- |"), que se repetem de verdade."""
    visible = {ch for ch in unit if not ch.isspace()}
    return len(visible) >= 2 and any(ch.isalnum() for ch in unit)


def _loop_spans(text: str) -> list[tuple[int, int, str]]:
    spans = []
    for match in _LOOP_RE.finditer(text):
        unit = match.group(1)
        if match.end() - match.start() >= _MIN_LOOP_CHARS and _is_meaningful_unit(
            unit
        ):
            spans.append((match.start(), match.end(), unit))
    return spans


def cap_repetition_loops(text: str) -> tuple[str, int]:
    """Reduz cada laço a uma ocorrência do trecho. Devolve (texto, nº de laços)."""
    spans = _loop_spans(text or "")
    if not spans:
        return text, 0
    pieces: list[str] = []
    cursor = 0
    for start, end, unit in spans:
        pieces.append(text[cursor:start])
        pieces.append(unit)
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces), len(spans)


# ── Só rótulos ───────────────────────────────────────────────────────────────
# Rótulos de boleto e documento fiscal. Com três ou mais deles e nenhuma data
# nem valor monetário, o modelo leu a moldura do documento e não os campos.
_LABEL_RE = re.compile(
    r"vencimento|valor\s+(?:do\s+)?(?:documento|cobrado|total)|nosso\s+n[uú]mero|"
    r"benefici[aá]rio|pagador|ag[eê]ncia|data\s+(?:do\s+)?documento|"
    r"data\s+(?:de\s+)?(?:emiss[aã]o|processamento)|carteira|esp[eé]cie|"
    r"cpf\s*/\s*cnpj|local\s+de\s+pagamento",
    re.IGNORECASE,
)
_MIN_LABELS = 3
_DATE_RE = re.compile(r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b")
_MONEY_RE = re.compile(r"\b\d{1,3}(?:\.\d{3})*,\d{2}\b")


def _labels_without_values(text: str) -> bool:
    labels = {m.group(0).lower() for m in _LABEL_RE.finditer(text)}
    if len(labels) < _MIN_LABELS:
        return False
    return not _DATE_RE.search(text) and not _MONEY_RE.search(text)


# ── Dígitos trocados por letras ─────────────────────────────────────────────
# Datas, CNPJs e valores escritos com letras parecidas com dígitos
# ("3O/O5/2OZG", "OZ.SIZ.SSS/SOOI-ZO", "IOB,39").
_LOOKALIKES = "OoIlZSBGDQ"
_D = rf"[\d{_LOOKALIKES}]"
_NUMERIC_SHAPES = (
    re.compile(rf"(?<![\w/]){_D}{{2}}/{_D}{{2}}/{_D}{{4}}(?![\w/])"),
    re.compile(rf"(?<![\w.]){_D}{{2}}\.{_D}{{3}}\.{_D}{{3}}/{_D}{{4}}-{_D}{{2}}(?!\w)"),
    re.compile(rf"(?<![\w.,]){_D}{{1,3}}(?:\.{_D}{{3}})*,{_D}{{2}}(?![\w,])"),
)
_MIN_GARBLED_TOKENS = 2


def _is_garbled(token: str, shape_index: int) -> bool:
    has_letter = any(ch in _LOOKALIKES for ch in token)
    if not has_letter:
        return False
    if shape_index == 2:
        # Valor: exige um dígito de verdade, para não pegar palavras como "SOB,DO".
        return any(ch.isdigit() for ch in token)
    return True


def _garbled_number_count(text: str) -> int:
    count = 0
    for index, shape in enumerate(_NUMERIC_SHAPES):
        count += sum(1 for m in shape.finditer(text) if _is_garbled(m.group(0), index))
    return count


def assess_ocr_text(text: str) -> list[str]:
    """Problemas de qualidade do texto de OCR; lista vazia quando parece bom."""
    text = text or ""
    if not text.strip():
        return []
    issues: list[str] = []
    if _loop_spans(text):
        issues.append(REPETITION_LOOP)
    if _labels_without_values(text):
        issues.append(LABELS_ONLY)
    if _garbled_number_count(text) >= _MIN_GARBLED_TOKENS:
        issues.append(GARBLED_NUMBERS)
    return issues
